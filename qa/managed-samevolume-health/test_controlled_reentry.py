"""Offline checks only. No Docker, host operations, providers or native launch."""
import contextlib, hashlib, io, json, os, runpy, socket, subprocess, sys, tarfile, tempfile, unittest
from pathlib import Path

HERE=Path(__file__).resolve().parent
a=runpy.run_path(str(HERE/'reentry_authority.py'))
oci=runpy.run_path(str(HERE/'oci_identity.py'))['image_manifest']


class SingleUse(unittest.TestCase):
    def test_grant_spends_once_even_after_requester_reopens(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); grant={'expires_at':120,'invocation':'one'}
            a['mark_once'](p,'issued',grant)
            a['spend_for_launch'](p,grant,80)
            with self.assertRaises(FileExistsError):
                a['spend_for_launch'](Path(d),dict(grant),81)
            self.assertEqual((p/'spent-for-launch').read_bytes(),a['wire'](grant))

    def test_issuer_can_never_issue_twice(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);a['mark_once'](p,'issued',{'invocation':'first'})
            with self.assertRaises(FileExistsError):
                a['mark_once'](p,'issued',{'invocation':'new'})
            self.assertEqual((p/'issued').read_bytes(),b'{"invocation":"first"}')

    def test_no_grant_no_spend(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(FileNotFoundError):
                a['spend_for_launch'](Path(d),{'expires_at':120},100)
            self.assertFalse((Path(d)/'spent-for-launch').exists())

    def test_changed_or_stale_grant_refused_without_consumption(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);grant={'expires_at':135,'iid':'one'};a['mark_once'](p,'issued',grant)
            for incoming,now in [({**grant,'iid':'two'},100),(grant,135),(grant,1)]:
                with self.subTest(incoming=incoming,now=now),self.assertRaises(RuntimeError):
                    a['spend_for_launch'](p,incoming,now)
                self.assertFalse((p/'spent-for-launch').exists())

    def test_real_pidfd_survives_round_trip_and_witnesses_child_retirement(self):
        import select
        with contextlib.ExitStack() as stack:
            left,right=socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
            stack.enter_context(left);stack.enter_context(right)
            child=subprocess.Popen([sys.executable,'-c','import sys; sys.stdin.read(1)'],stdin=subprocess.PIPE)
            try:
                fd=os.pidfd_open(child.pid);stack.callback(os.close,fd)
                a['packet'](left,{'original':'fixture'},fd)
                msg,peer=a['receive'](right,True);stack.callback(os.close,peer)
                self.assertEqual(msg,{'original':'fixture'});self.assertEqual(a['fd_live_pid'](peer),child.pid)
                child.stdin.close();self.assertEqual(child.wait(5),0)
                poll=select.poll();poll.register(peer,select.POLLIN);self.assertTrue(poll.poll(3000))
                with self.assertRaises(RuntimeError):a['fd_live_pid'](peer)
            finally:
                if child.poll() is None:child.kill();child.wait()
                if not child.stdin.closed:child.stdin.close()

    def test_missing_expected_fd_rejected(self):
        l,r=socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
        with l,r:
            a['packet'](l,'plain')
            with self.assertRaises(RuntimeError):a['receive'](r,True)


class LocalProcessReadiness(unittest.TestCase):
    # Disposable loopback-only child, same real PID owns the FLOCK and TCP listener.
    child_code = """import fcntl,http.server,json,sys
from pathlib import Path
fd=open(Path(sys.argv[1])/'worker.lock','a+')
if sys.argv[2]!='nolock':fcntl.flock(fd,fcntl.LOCK_EX)
class Handler(http.server.BaseHTTPRequestHandler):
 def do_GET(self):
  if self.path!='/healthz':self.send_error(404);return
  body=json.dumps({'status':'ok','worker':'degraded' if sys.argv[2]=='degraded' else 'ready','deferred_workspaces':0}).encode()
  self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(body)
 def log_message(self,*args):pass
server=http.server.HTTPServer(('127.0.0.1',0),Handler)
print(server.server_port,flush=True);server.serve_forever()
"""

    @contextlib.contextmanager
    def child(self,d,mode):
        c=subprocess.Popen([sys.executable,'-I','-c',self.child_code,str(d),mode],stdout=subprocess.PIPE,text=True)
        try:
            port=int(c.stdout.readline())
            fd=os.pidfd_open(c.pid)
            try:yield c.pid,fd,port
            finally:os.close(fd)
        finally:
            c.terminate();c.wait(5);c.stdout.close()

    def test_only_verified_listener_and_held_lock_pass_healthy_body(self):
        with tempfile.TemporaryDirectory() as d, self.child(d,'ready') as (pid,fd,port):
            guards=[]
            a['_sample_worker'](pid,fd,Path(d),lambda:guards.append(pid),port,'0100007F',os.getuid())
            self.assertEqual(guards,[pid,pid])
            with self.assertRaises(RuntimeError):
                a['_sample_worker'](pid,fd,Path(d),lambda:None,port,'00000000',os.getuid())

    def test_http_200_degraded_or_healthy_without_lock_refused(self):
        for mode in ('degraded','nolock'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as d,self.child(d,mode) as (pid,fd,port):
                with self.assertRaises(RuntimeError):
                    a['_sample_worker'](pid,fd,Path(d),lambda:None,port,'0100007F',os.getuid())


class OCIIdentity(unittest.TestCase):
    def fixture(self,p,arch='arm64',extra=False):
        records={}
        def put(data,kind):
            if not isinstance(data,bytes):data=json.dumps(data).encode()
            h=hashlib.sha256(data).hexdigest();records['blobs/sha256/'+h]=data
            return {'mediaType':kind,'size':len(data),'digest':'sha256:'+h}
        layer=put(b'test-layer','application/vnd.oci.image.layer.v1.tar')
        cfg=put({'os':'linux','architecture':arch,'rootfs':{'diff_ids':[layer['digest']]}},'application/vnd.oci.image.config.v1+json')
        typ='application/vnd.oci.image.manifest.v1+json'
        m={'schemaVersion':2,'mediaType':typ,'config':cfg,'layers':[layer]}
        desc=put(m,typ);variants=[desc]
        if extra:variants.append(put(dict(m,annotations={'test':'another manifest'}),typ))
        records['oci-layout']=b'{"imageLayoutVersion":"1.0.0"}'
        records['index.json']=json.dumps({'schemaVersion':2,'manifests':variants}).encode()
        with tarfile.open(p,'w') as t:
            for name,raw in records.items():
                m=tarfile.TarInfo(name);m.size=len(raw);t.addfile(m,io.BytesIO(raw))
        return cfg['digest'],desc['digest']

    def test_binds_actual_manifest_to_config(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'fixture.tar';iid,desc=self.fixture(p);self.assertEqual(oci(p,iid),desc)

    def test_rejects_other_config_architecture_or_ambiguous_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'fixture.tar'
            for arch,extra,wrong in [('amd64',False,False),('arm64',True,False),('arm64',False,True)]:
                with self.subTest(arch=arch,extra=extra,wrong=wrong):
                    iid,_=self.fixture(p,arch,extra)
                    with self.assertRaises(ValueError):oci(p,'sha256:'+'0'*64 if wrong else iid)

if __name__=='__main__':unittest.main()

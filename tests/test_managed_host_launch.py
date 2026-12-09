"""Candidate creation/admission tests. Docker responses here are a local scripted seam."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1]/"deploy"/"node404"/"deploy-cutline"
loader = importlib.machinery.SourceFileLoader("managed_launch_host_test",str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name,loader)
app = importlib.util.module_from_spec(spec)
loader.exec_module(app)
CID = "d"*64
IMAGE_ID = "sha256:"+"f"*64
IMAGE = app.REGISTRY+"@sha256:"+"7"*64
REV = "c"*40


class LaunchTests(unittest.TestCase):
    def fixture(self,path):
        d = {
            "{{.Image}}":IMAGE_ID,"{{.Config.Image}}":IMAGE,"{{.State.Status}}":"created",
            "{{.HostConfig.RestartPolicy.Name}}":"no","{{.Config.User}}":"10001:10001",
            "{{.HostConfig.Privileged}}":"false","{{.HostConfig.ReadonlyRootfs}}":"true",
            "{{.Config.WorkingDir}}":"/app","{{json .HostConfig.Init}}":"false",
            "{{json .HostConfig.CapAdd}}":"null","{{json .HostConfig.CapDrop}}":'["ALL"]',
            "{{.HostConfig.PidMode}}":"","{{.HostConfig.UsernsMode}}":"","{{.HostConfig.NetworkMode}}":"cutline-studio_default",
            "{{json .HostConfig.PortBindings}}":'{"8078/tcp":[{"HostIp":"127.0.0.1","HostPort":"8078"}]}',
            "{{json .NetworkSettings.Ports}}":'{"8078/tcp":[{"HostIp":"127.0.0.1","HostPort":"8078"}]}',
            "{{json .HostConfig.SecurityOpt}}":'["no-new-privileges:true"]',"{{json .Config.Entrypoint}}":"null",
            "{{json .Config.Cmd}}":json.dumps(app.M_CMD),"{{json .HostConfig.Tmpfs}}":'{"/tmp":""}',
            "{{.State.Running}}":"true","{{.State.Pid}}":"8001",
            }
        def inspect(cid,fmt):
            self.assertEqual(cid,CID)
            if fmt in d:
                return d[fmt]
            if fmt == app._ENV_NAMES: return "PATH\nCUTLINE_ADMISSION_LOCK"
            if fmt == app._ENV_PATH: return "PATH=/usr/local/bin:/usr/bin:/bin"
            if fmt.startswith("{{range .Config.Env}}"):
                return "yes"
            return d[fmt]
        return d,inspect

    def run_attempt(self, bad=None, alias=False, change_during_health=None):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)
            outer=p/"release.lock"
            outer.touch()
            data=p/"volume"
            data.mkdir()
            paths=["managed-owner.lock","admission.lock"]
            for name in paths:
                (p/name).touch()
            (p/"managed-reader").mkdir()
            (p/"managed-reader"/"reader-floor.json").write_bytes(b"{}")
            details,inspect=self.fixture(p)
            if bad: details.update(bad)
            def pin(path,kind):
                return [1, 15 if alias and kind in ("owner","release") else
                     14+["data","release","owner","control","authority"].index(kind),0,0o444]

            class Listener:
                def __enter__(self): return self
                def __exit__(self,*err): pass
                def bind(self,path): Path(path).touch()
                def listen(self,count): pass
            self.calls=[]
            def invoke(*args,**kwargs):
                self.calls.append(args)
                if "up" in args:
                    service=json.loads((p/"current.image.json").read_text())["services"]["studio"]
                    mount_list=[{"Type":"bind","Source":v["source"],"Destination":v["target"],"RW":False}
                                for v in service["volumes"]]
                    mount_list.append({"Type":"volume","Source":str(data),"Destination":"/data","RW":True})
                    details.setdefault("{{json .Mounts}}",json.dumps(mount_list))
            def paired(listener,**kw):
                self.calls.append(("paired",))
                self.assertEqual(kw["uid"],10001)
                self.assertEqual(kw["peer_pid"](),8001)
                kw["check"]()
                kw["health"]()
                ticket=list((p/"managed-sessions").glob("*/ticket.json"))[0]
                self.assertEqual(kw["digest"],app.hashlib.sha256(ticket.read_bytes()).hexdigest())
                self.assertEqual(json.loads(ticket.read_text())["invocation_id"],kw["invocation"])
            def verified(config,probe_fn):
                self.assertEqual((app.M_OFF,app.direct_managed_probe),(config,probe_fn))
                if change_during_health: details.update(change_during_health)
            policy=({"candidate_id":IMAGE,"source_sha256":"a"*64,"authority_id":"1"*32,
                     "generation":1,"authority_sha256":"b"*64,"contracts":["cutline.execution.v1"]},1,2)
            owner={}
            with outer.open("rb") as handle,patch.multiple(app,CONFIG=p,managed_policy=lambda _:policy,
                output=lambda *args: (json.dumps(["name=seccomp"]) if args[1]=="info" else
                    "linux/arm64" if "{{.Os}}/{{.Architecture}}" in args else IMAGE_ID),image_label=lambda *_:"1",trusted_dir=lambda path:path,
                pinned=pin,cid_named=lambda:CID,inspect=inspect,invoke=invoke,paired_session=paired,
                verify=verified,
                compose=lambda override,*args:("offline-compose",*args)),patch.object(app.socket,"socket",return_value=Listener()):
                app.managed_attempt(IMAGE,data,Mock(),handle.fileno(),owner)
            self.assertEqual(owner,{"cid":CID})
            return self.calls

    def test_container_created_verified_and_then_started_by_id(self):
        cmds=self.run_attempt()
        self.assertIn(("offline-compose","up","--no-start","--force-recreate","--no-build","--pull","never","--no-deps","studio"),cmds)
        self.assertEqual(cmds[-2:],[(app.DOCKER,"start",CID),("paired",)])
        self.assertFalse(any("up" in c and "--no-start" not in c for c in cmds))

    def test_wrong_image_command_mount_root_privileges_and_restart_never_start(self):
        for bad in [{"{{.Image}}":"sha256:"+"e"*64},{"{{json .Config.Entrypoint}}":'["override"]'},
                    {"{{.State.Status}}":"running"},{"{{.HostConfig.RestartPolicy.Name}}":"always"},
                    {"{{.Config.User}}":"0"},{"{{.HostConfig.Privileged}}":"true"},
                    {"{{json .Mounts}}":"[]"},{"{{json .HostConfig.Tmpfs}}":'{"/app":"ro"}'},
                    {app._ENV_NAMES:"PATH\nPYTHONPATH"},{app._ENV_PATH:"PATH=/data:/usr/bin"},
                    {app._ENV_NAMES:"PATH\nPATH"},{"{{.HostConfig.UsernsMode}}":"host"},
                    {"{{json .HostConfig.SecurityOpt}}":'["no-new-privileges","seccomp=unconfined"]'},
                    {"{{json .HostConfig.Init}}":"true"},{"{{json .HostConfig.CapAdd}}":'["SYS_ADMIN"]'}]:
            with self.subTest(bad=bad),self.assertRaises(RuntimeError):
                self.run_attempt(bad)
            self.assertNotIn((app.DOCKER,"start",CID),self.calls)

    def test_reject_wrong_declared_publication_before_start(self):
        for mapping in [{},{"8080/tcp":[]},{"8078/tcp":[{"HostIp":"", "HostPort":"8078"}]},
                        {"8078/tcp":[{"HostIp":"0.0.0.0","HostPort":"8078"}]},
                        {"8078/tcp":[{"HostIp":"127.0.0.1","HostPort":"8080"}]},
                        {"8078/tcp":[{"HostIp":"10.1.2.3","HostPort":"8078"}]}]:
            with self.subTest(mapping=mapping),self.assertRaises(RuntimeError):
                self.run_attempt({"{{json .HostConfig.PortBindings}}":json.dumps(mapping)})
            self.assertNotIn((app.DOCKER,"start",CID),self.calls)

    def test_effective_cid_mapping_mismatch_fails_before_health(self):
        altered = {"8078/tcp":[{"HostIp":"127.0.0.1","HostPort":"8078"},
                               {"HostIp":"10.2.3.4","HostPort":"8078"}]}
        with self.assertRaisesRegex(RuntimeError,"differs from the pinned candidate"):
            self.run_attempt({"{{json .NetworkSettings.Ports}}":json.dumps(altered)})
        self.assertIn((app.DOCKER,"start",CID),self.calls)

    def test_http_success_does_not_survive_pid_or_publication_change(self):
        changed={"8078/tcp":[{"HostIp":"127.0.0.1","HostPort":"8078"},{"HostIp":"10.0.0.1","HostPort":"8078"}]}
        for delta in [{"{{.State.Pid}}":"8002"},{"{{json .NetworkSettings.Ports}}":json.dumps(changed)}]:
            with self.subTest(change=delta),self.assertRaisesRegex(RuntimeError,"pinned candidate|same candidate"):
                self.run_attempt(change_during_health=delta)

    def test_direct_managed_http_explicitly_disables_proxies_and_redirects(self):
        from urllib.error import HTTPError
        from unittest.mock import MagicMock
        opener=MagicMock()
        opener.open.return_value.__enter__.return_value.status=200
        with patch.dict(os.environ,{"HTTP_PROXY":"http://example.invalid:80","NO_PROXY":""},clear=False), \
             patch.object(app,"build_opener",return_value=opener) as build:
            self.assertEqual(app.direct_managed_probe("/healthz"),200)
            args=build.call_args.args
            self.assertIsInstance(args[0],app.ProxyHandler)
            self.assertEqual(args[0].proxies,{})
            self.assertIsInstance(args[1],app.StopRedirect)
            opener.open.assert_called_once_with("http://127.0.0.1:8078/healthz",timeout=4)
            opener.open.side_effect=HTTPError("http://127.0.0.1:8078/sign-in",302,"redirect",{},None)
            self.assertEqual(app.direct_managed_probe("/sign-in"),302)
            with self.assertRaises(RuntimeError):
                app.direct_managed_probe("//example.invalid")

    @unittest.skipUnless(sys.platform=="linux" and shutil.which("unshare"),"requires isolated Linux network namespace")
    def test_real_loopback_ignores_inherited_proxy_and_does_not_follow_redirects(self):
        # Bind fixed 8078 only in a NEW net namespace without any external
        # interface or credentials. Never bind/probe a host service.
        code = r"""
import sys,os,socket,struct,fcntl,threading
import importlib.machinery as mach,importlib.util as util
from http.server import BaseHTTPRequestHandler, HTTPServer
ld=mach.SourceFileLoader('http_only_host',sys.argv[1]);spec=util.spec_from_loader(ld.name,ld)
h=util.module_from_spec(spec);ld.exec_module(h)
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as ctrl:
    flags=struct.unpack_from('H',fcntl.ioctl(ctrl,0x8913,struct.pack('16s24x',b'lo')),16)[0]
    fcntl.ioctl(ctrl,0x8914,struct.pack('16sH22x',b'lo',flags|1))
seen=[]
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        seen.append(self.path)
        table={'/healthz':200,'/sign-in':302,'/api/runs':401}
        self.send_response(table[self.path])
        if self.path=='/sign-in':self.send_header('Location','http://127.0.0.1:8078/healthz')
        self.end_headers()
with HTTPServer(('127.0.0.1',8078),Handler) as srv:
    thr=threading.Thread(target=srv.serve_forever,daemon=True);thr.start()
    os.environ.update(http_proxy='http://127.0.0.1:1',HTTP_PROXY='http://127.0.0.1:1',no_proxy='',NO_PROXY='')
    try:
        assert [h.direct_managed_probe(r) for r in ['/healthz','/sign-in','/api/runs']]==[200,302,401]
        assert seen==['/healthz','/sign-in','/api/runs'],seen
    finally:srv.shutdown();thr.join(timeout=3)
"""
        res=subprocess.run(["unshare","-Urn",sys.executable,"-c",code,str(SCRIPT)],capture_output=True,text=True,timeout=12)
        if res.returncode and res.stderr.startswith("unshare: unshare failed: Operation not permitted"):
            self.skipTest("runner denies private network namespaces")
        self.assertEqual(res.returncode,0,res.stderr)

    def test_aliased_locks_never_create_container(self):
        with self.assertRaisesRegex(RuntimeError,"Aliased"):
            self.run_attempt(alias=True)
        self.assertFalse(self.calls)

    def test_changed_name_stops_only_pinned_container_and_refuses_success(self):
        with patch.object(app,"cid_named",return_value="a"*64),patch.object(app,"invoke") as cmd,              patch.object(app,"inspect",return_value="false/0/false"),self.assertRaisesRegex(RuntimeError,"Cannot verify"):
            app.stop_verified(retire=True,expected=CID)
        self.assertTrue(all(CID in call.args and "a"*64 not in call.args for call in cmd.call_args_list))
        self.assertFalse(any("rm" in call.args for call in cmd.call_args_list))

    def test_same_image_or_partial_floor_never_falls_through_to_legacy_health(self):
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as td,patch.multiple(app,CONFIG=Path(td),protected=lambda p:p,
            runtime_config=lambda:{},host_release_mutex=lambda:nullcontext(2),
            managed_deploy=Mock(side_effect=RuntimeError("managed only")),switch=Mock(),verify=Mock(),output=Mock()),              patch.object(app.os,"geteuid",return_value=0):
            (Path(td)/"managed-reader").touch()
            with self.assertRaisesRegex(RuntimeError,"managed only"):
                app.deploy(REV,IMAGE.split("@")[1],"local","not-a-token")
            app.managed_deploy.assert_called_once()
            app.switch.assert_not_called()
            app.verify.assert_not_called()
            app.output.assert_not_called()

    @unittest.skipUnless(sys.platform=="linux" and shutil.which("unshare"),"requires Linux user namespaces")
    def test_genuine_root_policy_and_locks_in_disposable_userns_chroot(self):
        code = r"""
import sys,os,json,importlib.machinery as mach,importlib.util as util,fcntl
from pathlib import Path
ld=mach.SourceFileLoader('ns_host',sys.argv[1]); spec=util.spec_from_loader(ld.name,ld)
h=util.module_from_spec(spec);ld.exec_module(h)
os.chroot(sys.argv[2]);os.chdir('/')
h.CONFIG=Path('/private');h.CONFIG.mkdir(mode=0o755);a=h.CONFIG/'managed-reader';a.mkdir()
image=h.REGISTRY+'@sha256:'+'4'*64; contract='cutline.execution.v1'
floor=dict(schema_version='cutline.reader-authority.v1',authority_id='2'*32,generation=2,required_contracts=[contract])
policy=dict(schema='cutline.managed-images.v1',authority_id='2'*32,minimum_generation=2,minimum_contracts=[contract],
            images={image:dict(source_sha256='a'*64,supported_contracts=[contract])})
(a/'reader-floor.json').write_bytes(h.encoded(floor));(h.CONFIG/'managed-images.json').write_bytes(h.encoded(policy))
assert os.getuid()==0 and h.managed_policy(image)[0]['generation']==2
lock=h.CONFIG/'admission.lock';lock.touch();owner=h.CONFIG/'managed-owner.lock';owner.touch()
with h.host_release_mutex() as outer,h.protected_open(lock) as fd:
    gate=h.ManagedGate(fd,lock);gate.acquire()
    for name in ['release.lock','admission.lock']:
        with (h.CONFIG/name).open('rb') as other:
            try: fcntl.flock(other,fcntl.LOCK_SH|fcntl.LOCK_NB)
            except BlockingIOError: pass
            else: raise AssertionError('exclusive lock missing')
    gate.release()
    with lock.open('rb') as other:fcntl.flock(other,fcntl.LOCK_SH|fcntl.LOCK_NB)
bad=h.CONFIG/'managed-images.json';other=h.CONFIG/'linked';os.link(bad,other)
try:h.managed_policy(image)
except RuntimeError:pass
else:raise AssertionError('hardlinked root file accepted')
other.unlink();bad.chmod(0o666)
try:h.managed_policy(image)
except RuntimeError:pass
else:raise AssertionError('writable root policy accepted')
"""
        with tempfile.TemporaryDirectory() as td:
            res = subprocess.run(["unshare","-Ur",sys.executable,"-c",code,str(SCRIPT),td],
                                 capture_output=True, text=True, timeout=15)
            if res.returncode and res.stderr.startswith("unshare: unshare failed: Operation not permitted"):
                self.skipTest("runner denies private user namespaces")
            self.assertEqual(res.returncode,0,res.stderr)

if __name__=="__main__":
    unittest.main()

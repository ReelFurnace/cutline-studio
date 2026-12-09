"""Actual root-owned app-side socket pair inside private user/mount/net namespace.

The host below is a protocol test driver, NOT the installed host helper. Parent
integration QA separately pairs the actual helper. No Docker identity claim.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
# Executed as namespace-root inside a private chroot. No credential override in
# runtime code; the same UID0 checks and fixed protected paths are exercised.
DRIVER = r"""
import fcntl,hashlib,http.client,json,os,signal,socket,stat,struct,subprocess,sys,time
from pathlib import Path
sys.path.insert(0,'/app')
from cutline.db import Store
from cutline.managed_lifecycle import source_digest,identity,PATHS
case=sys.argv[1]
os.umask(0o077)
Path('/data').mkdir(mode=0o700)
store=Store('/data')
with store.tx() as cx:
 cx.execute("INSERT INTO runs(id,state,topic,voice,mode,cap) VALUES ('held','hold','Fixture','Kore','fixture',200)")
 cx.execute("INSERT INTO steps(run_id,name,ordinal,state,provider,request_id,ceiling) VALUES ('held','shot 1',1,'accepted','gemini','fake-accepted',24)")
 cx.execute("INSERT INTO steps(run_id,name,ordinal,state,provider,request_id,ceiling) VALUES ('held','script',0,'uncertain','gemini',NULL,10)")
 cx.execute("INSERT INTO budget_records(run_id,step,ceiling,disposition) VALUES ('held','shot 1',24,'exposure'),('held','script',10,'reserved')")
def rows():
 with store.tx(False) as cx:return {t:[tuple(r) for r in cx.execute('SELECT * FROM '+t+' ORDER BY 1,2')] for t in ('runs','steps','budget_records')}
original=rows()
Path('/run/cutline-managed').mkdir(mode=0o755)
Path('/run/cutline-reader').mkdir(mode=0o755)
for p in ('/run/cutline-admission.lock','/run/cutline-owner.lock'):Path(p).touch(mode=0o644)
authority={'schema_version':'cutline.reader-authority.v1','authority_id':'a'*32,'generation':1,'required_contracts':['cutline.execution.v1']}
p=Path('/run/cutline-reader/reader-floor.json');p.write_text(json.dumps(authority));p.chmod(0o644)
if case.startswith('preflight_'):
 Path('/observer').mkdir()
 Path('/observer/sitecustomize.py').write_text("import sys\ndef audit(e,a):\n if e=='sqlite3.connect' or e=='socket.bind':\n  with open('/events','a') as f:f.write(e+'\\n')\nsys.addaudithook(audit)\n")
 env={'PATH':os.defpath,'PYTHONDONTWRITEBYTECODE':'1','PYTHONPATH':'/observer','CUTLINE_LIFECYCLE_MODE':'managed','CUTLINE_MANAGED_LAUNCH':'/run/cutline-managed/ticket.json','CUTLINE_ADMISSION_LOCK':'/run/cutline-admission.lock',**{k:'0' for k in ('CUTLINE_ENABLE_LIVE','CUTLINE_PUBLIC_LIVE','CUTLINE_ENABLE_TOPIC_SUGGESTIONS','CUTLINE_PUBLIC_SIGNUP')}}
 ticket=Path('/run/cutline-managed/ticket.json')
 if case!='preflight_missing':
  m={'schema':'cutline.managed-launch.v1','invocation_id':'b'*32,'candidate_id':'ghcr.io/reelfurnace/cutline-studio@sha256:'+'c'*64,'source_sha256':source_digest(),'expires_at':int(time.time())-1,'authority_id':'a'*32,'generation':1,'authority_sha256':'d'*64,'contracts':['cutline.execution.v1'],'pins':{}}
  ticket.write_text(json.dumps(m));ticket.chmod(0o666 if case=='preflight_unsafe' else 0o644)
 if case=='preflight_stripped':env.pop('CUTLINE_LIFECYCLE_MODE');env.pop('CUTLINE_MANAGED_LAUNCH')
 child=subprocess.run([sys.executable,'-m','cutline.server','--data','/data','--port','18078'],cwd='/app',env=env,capture_output=True,text=True,timeout=8)
 assert child.returncode==2,(child.returncode,child.stdout,child.stderr)
 assert 'MANAGED_LIFECYCLE_UNAVAILABLE' in child.stderr
 assert not Path('/events').exists()
 assert rows()==original
 print(json.dumps({'case':case,'pre_store_refused':True,'namespace_uid':os.getuid(),'paid_rows_unchanged':True}))
 sys.exit(0)
listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);listener.bind('/run/cutline-managed/control.sock');os.chmod('/run/cutline-managed/control.sock',0o622);listener.listen();listener.settimeout(8)
manifest={'schema':'cutline.managed-launch.v1','invocation_id':'b'*32,'candidate_id':'ghcr.io/reelfurnace/cutline-studio@sha256:'+'c'*64,'source_sha256':source_digest(),'expires_at':int(time.time())+60,'authority_id':'a'*32,'generation':1,'authority_sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'contracts':['cutline.execution.v1'],'pins':{k:identity(v.stat()) for k,v in PATHS.items()}}
raw=json.dumps(manifest).encode();Path('/run/cutline-managed/ticket.json').write_bytes(raw);Path('/run/cutline-managed/ticket.json').chmod(0o644)
digest=hashlib.sha256(raw).hexdigest()
def frame(kind):return {'schema':'cutline.managed-control.v1','type':kind,'invocation_id':'b'*32,'manifest_sha256':digest}
Path('/observer').mkdir()
Path('/observer/sitecustomize.py').write_text('''import sys,os,json
log='/events'
def audit(event,args):
 if event=='sqlite3.connect' or event=='socket.bind':
  with open(log,'a') as stream:stream.write(event+'\\n')
sys.addaudithook(audit)
''')
flags={k:'0' for k in ('CUTLINE_ENABLE_LIVE','CUTLINE_PUBLIC_LIVE','CUTLINE_ENABLE_TOPIC_SUGGESTIONS','CUTLINE_PUBLIC_SIGNUP')}
env={'PATH':os.defpath,'PYTHONDONTWRITEBYTECODE':'1','PYTHONPATH':'/observer','CUTLINE_LIFECYCLE_MODE':'managed','CUTLINE_MANAGED_LAUNCH':'/run/cutline-managed/ticket.json','CUTLINE_ADMISSION_LOCK':'/run/cutline-admission.lock',**flags}
if case=='stripped':env.pop('CUTLINE_LIFECYCLE_MODE');env.pop('CUTLINE_MANAGED_LAUNCH')
if case=='source':manifest['source_sha256']='d'*64;Path('/run/cutline-managed/ticket.json').write_text(json.dumps(manifest))
if case=='unsupported':authority['required_contracts']=['cutline.execution.v2'];p.write_text(json.dumps(authority))
ownerfd=None
if case=='owner':
 ownerfd=os.open('/run/cutline-owner.lock',os.O_RDONLY);fcntl.flock(ownerfd,fcntl.LOCK_EX|fcntl.LOCK_NB)
gate=os.open('/run/cutline-admission.lock',os.O_RDONLY);fcntl.flock(gate,fcntl.LOCK_EX|fcntl.LOCK_NB)
child=subprocess.Popen([sys.executable,'-m','cutline.server','--data','/data','--port','18078'],cwd='/app',env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
connection=None
try:
 if case in ('stripped','source','unsupported','owner'):
  out,err=child.communicate(timeout=8)
 else:
  connection,_=listener.accept();connection.settimeout(8)
  pid,uid,_=struct.unpack('3i',connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12));assert pid==child.pid and uid==0
  def recv():
   data=b''
   while not data.endswith(b'\n'):
    c=connection.recv(1);assert c;data+=c;assert len(data)<=1024
   return json.loads(data)
  assert recv()==frame('CONTROL_READY')
  assert not Path('/events').exists(),Path('/events').read_text() if Path('/events').exists() else ''
  if case=='authority':p.write_text(p.read_text()+' ')
  if case=='lock':Path('/run/cutline-admission.lock').rename('/run/old.lock');Path('/run/cutline-admission.lock').touch(mode=0o644)
  if case!='early':fcntl.flock(gate,fcntl.LOCK_UN)
  if case=='eof':connection.close();connection=None
  else:
   command=frame('START')
   if case=='invalid':command['invocation_id']='e'*32
   connection.sendall(json.dumps(command).encode()+b'\n')
  if case in ('positive','uncommitted','badcommit'):
   assert recv()==frame('DATA_READY')
   def health():
    h=http.client.HTTPConnection('127.0.0.1',18078,timeout=3);h.request('GET','/healthz');r=h.getresponse();assert r.status==200;r.read();h.close()
   health()
   if case=='positive':
    connection.sendall(json.dumps(frame('COMMIT')).encode()+b'\n');assert recv()==frame('COMMITTED')
   elif case=='badcommit':connection.sendall(json.dumps(frame('START')).encode()+b'\n')
   connection.close();connection=None
   if case=='positive':
    health();child.send_signal(signal.SIGTERM)
   out,err=child.communicate(timeout=12)
   assert child.returncode==0,(out,err)
   assert rows()==original,rows()
   assert 'sqlite3.connect' in Path('/events').read_text()
  else:
   out,err=child.communicate(timeout=8)
 if case not in ('positive','uncommitted','badcommit'):
  assert child.returncode==2,(child.returncode,out,err)
  assert not Path('/events').exists(),Path('/events').read_text() if Path('/events').exists() else ''
  assert rows()==original
 print(json.dumps({'case':case,'exit':child.returncode,'namespace_uid':os.getuid(),'paid_rows_unchanged':True,'events':Path('/events').read_text().splitlines() if Path('/events').exists() else []}))
finally:
 if child.poll() is None:child.kill();child.wait()
 if connection is not None:connection.close()
 listener.close();os.close(gate)
 if ownerfd is not None:os.close(ownerfd)
"""


class NativeManagedPairTests(unittest.TestCase):
    def run_case(self, case):
        if not shutil.which('unshare') or not shutil.which('mount') or not Path('/usr/sbin/chroot').exists():
            self.skipTest('Private Linux namespaces unavailable; not a qualification pass')
        with tempfile.TemporaryDirectory(prefix='managed-native-ns-',dir=ROOT.parent) as temp:
            root=Path(temp)/'root';root.mkdir()
            driver=Path(temp)/'driver.py';driver.write_text(DRIVER)
            # Mounts exist only in the child private mount namespace. Production
            # root, /run and volumes are never changed; no network interface but lo.
            script=r'''
set -eu
mount --make-rprivate /
ROOT=$1; APP=$2; DRIVER=$3; PYTHON=$4; CASE=$5; VENV=$6; RUNTIME=$7
for src in /usr /lib /lib64 "$RUNTIME" "$VENV"; do
  test -d "$src" || continue
  mkdir -p "$ROOT$src"
  mount --bind "$src" "$ROOT$src"
  mount -o remount,bind,ro,nosuid,nodev "$ROOT$src"
done
mkdir -p "$ROOT/app" "$ROOT/run" "$ROOT/tmp" "$ROOT/proc" "$ROOT/dev"
mount --bind "$APP" "$ROOT/app"
mount -o remount,bind,ro,nosuid,nodev "$ROOT/app"
cp "$DRIVER" "$ROOT/driver.py"
"$PYTHON" -c 'import socket,fcntl,struct;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);r=fcntl.ioctl(s.fileno(),0x8913,struct.pack("16sH",b"lo",0));flags=struct.unpack("16sH",r[:18])[1];fcntl.ioctl(s.fileno(),0x8914,struct.pack("16sH",b"lo",flags|1))'
exec /usr/sbin/chroot "$ROOT" "$PYTHON" /driver.py "$CASE"
'''
            result=subprocess.run(['unshare','-Urnm','sh','-c',script,'probe',str(root),str(ROOT),str(driver),sys.executable,case,sys.prefix,sys.base_prefix],env={'PATH':os.defpath,'LANG':'C.UTF-8','PYTHONDONTWRITEBYTECODE':'1'},capture_output=True,text=True,timeout=45)
            self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)
            return json.loads(result.stdout.splitlines()[-1])

    def test_protected_policy_refuses_before_store_without_transport(self):
        for case in ('preflight_missing','preflight_unsafe','preflight_expired','preflight_stripped'):
            with self.subTest(case=case):self.run_case(case)

    def test_real_native_start_health_commit_and_stop_preserve_receipts(self):
        self.run_case('positive')

    def test_invalid_start_never_opens_store(self):
        for case in ('invalid','eof','early','authority','lock'):
            with self.subTest(case=case):self.run_case(case)

    def test_partial_source_unsupported_and_duplicate_owner_refuse(self):
        for case in ('stripped','source','unsupported','owner'):
            with self.subTest(case=case):self.run_case(case)

    def test_missing_or_bad_commit_drains_running_native_services(self):
        for case in ('uncommitted','badcommit'):
            with self.subTest(case=case):self.run_case(case)


if __name__=='__main__':unittest.main()

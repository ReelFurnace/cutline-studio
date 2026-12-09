#!/usr/bin/env python3
"""Offline native peer slice. Never equate this with Docker/host qualification.

Uses the exact host paired_session (no monkeypatch) and actual native command.
Namespace UID0 is an explicit mapped-root fixture, not production UID10001.
No registry, Docker mutations, providers, installed host or production data.

A blocked namespace preflight writes integration.json, returns nonzero, and
runs no candidate cases. Use an approved isolated Linux qualification runner;
do not loosen host policy or interpret the preflight as acceptance. A ready
preflight still requires all five cases; Docker/ARM evidence remains separate.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import threading
import time
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CASES = ('positive', 'wrong_peer', 'rejected_control', 'changed_authority', 'health_failure')
SCHEMA = 'cutline.managed-pair.integration.v1'
NATIVE_NAMESPACE = ('unshare', '-Urnm', '--pid', '--fork', '--kill-child=SIGKILL')
PREFLIGHT_READY = 'cutline.native-namespace.ready.v1'



def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_binding(root=ROOT):
    paths = sorted((root / 'cutline').rglob('*.py')) + [
        root / 'deploy/node404/deploy-cutline', root / 'tools/qualify_managed_pair.py']
    if any(path.is_symlink() or not path.is_file() for path in paths):
        raise ValueError('source binding requires regular non-symlink files')
    return {path.relative_to(root).as_posix(): digest(path) for path in paths}


def validate_binding(raw, root=ROOT):
    def unique(items):
        out = dict(items)
        if len(out) != len(items):
            raise ValueError('duplicate binding key')
        return out
    binding = json.loads(raw, object_pairs_hook=unique)
    if type(binding) is not dict or binding.get('source_files') != source_binding(root):
        raise ValueError('binding must contain exact source_files hash map')
    return hashlib.sha256(raw).hexdigest()


def validate_authority_evidence(records, pid, before_digest, after_digest):
    """Typed child observation, not inference from the public generic exit."""
    if not before_digest or not after_digest or before_digest == after_digest:
        raise ValueError('controlled authority transition missing')
    if len(records) != 1:
        raise ValueError('exactly one typed reader revalidation failure required')
    record = records[0]
    expected = {'event':'reader_revalidation_exception', 'pid':pid,
        'source':'/app/cutline/reader_authority.py', 'function':'assert_current',
        'exception_type':'ReaderAuthorityUnavailable',
        'exception_module':'cutline.reader_authority', 'code':'AUTHORITY_CHANGED',
        'before_digest':before_digest, 'after_digest':after_digest}
    if {key:record.get(key) for key in expected} != expected:
        raise ValueError('wrong typed reader revalidation observation')


# Runs only in a private chroot/net/mount namespace; no source modifications.
PROBE = r'''
import fcntl, hashlib, http.client, json, os, runpy, signal, socket, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, '/app')
from cutline.db import Store
from cutline.managed_lifecycle import source_digest, identity, PATHS
from tools.qualify_managed_pair import validate_authority_evidence
case = sys.argv[1]
os.umask(0o077)
helper_path = '/app/deploy/node404/deploy-cutline'
host = runpy.run_path(helper_path, run_name='independent_host_fixture')
# Capability failure precedes all candidate construction and is NOT skipped.
try:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
except OSError as exc:
    print(json.dumps({'status':'blocked','capability':'AF_UNIX','errno':exc.errno}))
    sys.exit(77)
Path('/data').mkdir(mode=0o700)
store = Store('/data')
with store.tx() as cx:
    cx.execute("INSERT INTO runs(id,state,topic,voice,mode,cap) VALUES ('held','hold','Synthetic','Kore','fixture',200)")
    cx.execute("INSERT INTO steps(run_id,name,ordinal,state,provider,request_id,ceiling) VALUES ('held','shot 1',1,'accepted','gemini','synthetic-accepted',24)")
    cx.execute("INSERT INTO steps(run_id,name,ordinal,state,provider,request_id,ceiling) VALUES ('held','script',0,'uncertain','gemini',NULL,10)")
    cx.execute("INSERT INTO budget_records(run_id,step,ceiling,disposition) VALUES ('held','shot 1',24,'exposure'),('held','script',10,'reserved')")
def rows():
    with store.tx(False) as cx:
        return {t:[tuple(r) for r in cx.execute('SELECT * FROM '+t+' ORDER BY 1,2')] for t in ('runs','steps','budget_records')}
original = rows()
for name in ('cutline-managed', 'cutline-reader'):
    Path('/run', name).mkdir(mode=0o755)
for name in ('cutline-admission.lock','cutline-owner.lock','outer.lock'):
    Path('/run',name).touch(mode=0o644)
floor = Path('/run/cutline-reader/reader-floor.json')
floor.write_text(json.dumps({'schema_version':'cutline.reader-authority.v1','authority_id':'a'*32,'generation':1,'required_contracts':['cutline.execution.v1']}))
floor.chmod(0o644)
listener.bind('/run/cutline-managed/control.sock')
os.chmod('/run/cutline-managed/control.sock',0o622)
listener.listen(1)
invocation = 'b'*32
pins = {k:identity(v.stat()) for k,v in PATHS.items()}
ticket = {'schema':'cutline.managed-launch.v1','invocation_id':invocation,'candidate_id':'ghcr.io/reelfurnace/cutline-studio@sha256:'+'c'*64,'source_sha256':source_digest(),'expires_at':int(time.time())+90,'authority_id':'a'*32,'generation':1,'authority_sha256':hashlib.sha256(floor.read_bytes()).hexdigest(),'contracts':['cutline.execution.v1'],'pins':pins}
raw = host['encoded'](ticket)
Path('/run/cutline-managed/ticket.json').write_bytes(raw)
Path('/run/cutline-managed/ticket.json').chmod(0o644)
manifest_hash = hashlib.sha256(raw).hexdigest()
Path('/observer').mkdir()
Path('/observer/sitecustomize.py').write_text("import sys,json,os,time\n\ndef audit(e,a):\n    if e in ('sqlite3.connect','socket.bind'):\n        with open('/events','a') as f:\n            f.write(json.dumps({'event':e,'pid':os.getpid(),'time_ns':time.monotonic_ns()})+'\\n')\nsys.addaudithook(audit)\n\ndef observe(frame,event,arg):\n    if frame.f_code.co_filename != '/app/cutline/reader_authority.py' or frame.f_code.co_name != 'assert_current':\n        return None\n    if event == 'exception':\n        kind,error,_ = arg\n        previous=frame.f_locals.get('self')\n        current=frame.f_locals.get('current')\n        record={'event':'reader_revalidation_exception','pid':os.getpid(),\n            'source':frame.f_code.co_filename,'function':frame.f_code.co_name,\n            'exception_type':kind.__name__,'exception_module':kind.__module__,\n            'code':getattr(error,'code',None),\n            'before_digest':getattr(previous,'document_sha256',None),\n            'after_digest':getattr(current,'document_sha256',None),\n            'time_ns':time.monotonic_ns()}\n        with open('/authority-events','a') as f:f.write(json.dumps(record)+'\\n')\n    return observe\nsys.settrace(observe)\n")
def events():
    return [json.loads(line) for line in Path('/events').read_text().splitlines()] if Path('/events').exists() else []
fd = os.open('/run/cutline-admission.lock',os.O_RDONLY)
gate = host['ManagedGate'](fd,Path('/run/cutline-admission.lock'))
gate.acquire()
outer = os.open('/run/outer.lock',os.O_RDONLY)
fcntl.flock(outer,fcntl.LOCK_EX|fcntl.LOCK_NB)
# Independent process/open file description; never accidentally tests same fd.
def excluded():
    code="import os,fcntl;f=os.open('/run/outer.lock',os.O_RDONLY);fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)"
    r=subprocess.run([sys.executable,'-c',code],capture_output=True,env={'PATH':os.defpath},timeout=3)
    assert r.returncode != 0 and b'BlockingIOError' in r.stderr, r.stderr
trace=[]
peer_observations=[]
def profile(frame,event,arg):
    if frame.f_code.co_filename != helper_path: return
    if event=='return' and frame.f_code.co_name=='paired_session':
        peer_observations.append({k:frame.f_locals.get(k) for k in ('pid','peer_uid','uid')})
    if event=='return' and frame.f_code.co_name=='receive' and type(arg) is dict:
        trace.append({'direction':'received','type':arg.get('type'),'time_ns':time.monotonic_ns()})
    if event=='call' and frame.f_code.co_name=='send':
        trace.append({'direction':'sent','type':frame.f_locals['frame'].get('type'),'time_ns':time.monotonic_ns()})
flags={k:'0' for k in ('CUTLINE_ENABLE_LIVE','CUTLINE_PUBLIC_LIVE','CUTLINE_ENABLE_TOPIC_SUGGESTIONS','CUTLINE_PUBLIC_SIGNUP')}
env={'PATH':os.defpath,'PYTHONPATH':'/observer','PYTHONDONTWRITEBYTECODE':'1','CUTLINE_LIFECYCLE_MODE':'managed','CUTLINE_MANAGED_LAUNCH':'/run/cutline-managed/ticket.json','CUTLINE_ADMISSION_LOCK':'/run/cutline-admission.lock',**flags}
child=subprocess.Popen([sys.executable,'-m','cutline.server','--data','/data','--port','18078'],cwd='/app',env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
checks=[]
authority_after=None
def peer_pid():
    assert child.poll() is None, 'native candidate exited'
    return child.pid

def check():
    global authority_after
    excluded()
    checks.append({'gate_held':gate.held,'events':events(),'time_ns':time.monotonic_ns()})
    if len(checks)==1:
        assert gate.held and events()==[], 'SQLite/listener before START'
        assert rows()==original
        if case=='changed_authority':
            floor.write_text(floor.read_text()+' ')
            authority_after=hashlib.sha256(floor.read_bytes()).hexdigest()
        if case=='rejected_control': raise RuntimeError('fixture rejected control')
    # Same protected root and inode paths as child, not parallel lookalike fixture.
    assert all(identity(v.stat())==pins[k] for k,v in PATHS.items())

def health():
    assert not gate.held
    assert any(e['event']=='sqlite3.connect' and e['pid']==child.pid for e in events())
    conn=http.client.HTTPConnection('127.0.0.1',18078,timeout=3)
    try:
        conn.request('GET','/healthz');response=conn.getresponse();body=response.read()
        assert response.status==200,(response.status,body)
    finally: conn.close()
    if case=='health_failure': raise RuntimeError('fixture rejected healthy provisional candidate')
error=None
try:
    sys.setprofile(profile)
    try:
        host['paired_session'](listener,uid=10001 if case=='wrong_peer' else 0,peer_pid=peer_pid,gate=gate,check=check,health=health,invocation=invocation,digest=manifest_hash,deadline=time.monotonic()+20)
    except Exception as exc:
        error=type(exc).__name__+': '+str(exc)
    finally:sys.setprofile(None)
    if case=='positive':
        assert error is None,error
        assert [e['type'] for e in trace]==['CONTROL_READY','START','DATA_READY','COMMIT','COMMITTED'],trace
        health() # actual helper socket closed after COMMITTED; app must survive
        excluded()
        child.send_signal(signal.SIGTERM)
    else:
        assert error is not None,'expected refusal unexpectedly succeeded'
        # Even if EX disappears after rejection, socket EOF cannot become START.
        if gate.held:gate.release()
    out,err=child.communicate(timeout=15)
    assert child.returncode==(0 if case in ('positive','health_failure') else 2),(child.returncode,out,err)
    expected = {
        'positive': (None,['CONTROL_READY','START','DATA_READY','COMMIT','COMMITTED'],4),
        'wrong_peer': ('RuntimeError: Managed peer is not the actual candidate PID and UID.',[],0),
        'rejected_control': ('RuntimeError: fixture rejected control',['CONTROL_READY'],1),
        'changed_authority': ('RuntimeError: Managed peer disconnected before acknowledgement.',['CONTROL_READY','START'],1),
        'health_failure': ('RuntimeError: fixture rejected healthy provisional candidate',['CONTROL_READY','START','DATA_READY'],2),
    }
    expected_error, expected_trace, expected_checks = expected[case]
    assert error==expected_error,(error,expected_error)
    assert [e['type'] for e in trace]==expected_trace,trace
    assert len(checks)==expected_checks,checks
    assert peer_observations==[{'pid':child.pid,'peer_uid':0,'uid':10001 if case=='wrong_peer' else 0}],peer_observations
    authority_evidence=[json.loads(line) for line in Path('/authority-events').read_text().splitlines()] if Path('/authority-events').exists() else []
    authority_transition={'before':ticket['authority_sha256'],'after':authority_after}
    if case=='changed_authority':
        validate_authority_evidence(authority_evidence,child.pid,ticket['authority_sha256'],authority_after)
        assert authority_evidence[0]['time_ns'] >= next(e['time_ns'] for e in trace if e['type']=='START')
    assert rows()==original,'synthetic accepted/uncertain exposure changed'
    if case not in ('positive','health_failure'):
        assert events()==[],events()
    assert not any(e['type']=='COMMITTED' for e in trace) or case=='positive'
    owner=os.open('/run/cutline-owner.lock',os.O_RDONLY)
    fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB);os.close(owner)
    excluded()
    print(json.dumps({'status':'passed','case':case,'scope':'native-peer-mapped-root','uid':os.getuid(),'native_pid':child.pid,'host_pid':os.getpid(),'trace':trace,'peer_observations':peer_observations,'authority_evidence':authority_evidence,'authority_transition':authority_transition,'checks':checks,'events':events(),'returncode':child.returncode,'expected_refusal':error,'synthetic_rows_unchanged':True,'owner_released_after_exit':True,'pins':pins,'stderr':err}))
finally:
    if child.poll() is None:child.kill();child.wait()
    listener.close();os.close(fd);os.close(outer)
'''

NAMESPACE = r'''
set -eu
mount --make-rprivate /
ROOT=$1; APP=$2; DRIVER=$3; PYTHON=$4; CASE=$5; VENV=$6; RUNTIME=$7
for src in /usr /lib /lib64 "$RUNTIME" "$VENV"; do
 test -d "$src" || continue
 mkdir -p "$ROOT$src"; mount --bind "$src" "$ROOT$src"
 mount -o remount,bind,ro,nosuid,nodev "$ROOT$src"
done
mkdir -p "$ROOT/app" "$ROOT/run" "$ROOT/tmp"
mount --bind "$APP" "$ROOT/app"; mount -o remount,bind,ro,nosuid,nodev "$ROOT/app"
cp "$DRIVER" "$ROOT/probe.py"
"$PYTHON" -c 'import socket,fcntl,struct;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);r=fcntl.ioctl(s.fileno(),0x8913,struct.pack("16sH",b"lo",0));flags=struct.unpack("16sH",r[:18])[1];fcntl.ioctl(s.fileno(),0x8914,struct.pack("16sH",b"lo",flags|1))'
exec /usr/sbin/chroot "$ROOT" "$PYTHON" /probe.py "$CASE"
'''


class FixtureCancelled(RuntimeError):
    """An owned fixture was interrupted; never an acceptance result."""


def _wait_owned_group_quiescent(group, timeout=3):
    """Observe only process metadata; do not reap the leader until none run.

    The leader remains an unreaped child, pinning its group/session identifier.
    Zombies no longer execute or own file descriptors; Popen reaps our child.
    """
    deadline=time.monotonic()+timeout
    while True:
        live=[]
        for path in Path('/proc').iterdir():
            if not path.name.isdecimal():continue
            try:
                fields=(path/'stat').read_text().rsplit(')',1)[1].split()
            except (FileNotFoundError, ProcessLookupError):
                # procfs may report either ENOENT or ESRCH as a listed PID exits.
                continue
            # Fields after comm: state, ppid, pgrp, session. No command line,
            # environment, credentials or unrelated process contents are read.
            if int(fields[2])==group and int(fields[3])==group and fields[0] not in ('Z','X'):
                live.append(int(path.name))
        if not live:return
        if time.monotonic()>=deadline:
            raise RuntimeError('owned fixture process group did not quiesce')
        time.sleep(.01)


def run_owned(command, *, env, timeout, terminate_grace=0.3):
    """Run in a new session; terminate the entire owned group on interruption.

    The native command additionally owns a child PID namespace whose init is
    killed by unshare on parent death. No PID read from fixture data is signaled.
    Only the process group created by this Popen is ever targeted.
    """
    process = None
    old_handlers = {}
    pending_signal = None
    def cancel(signum, frame):
        # Never throw asynchronously across ownership acquisition or cleanup.
        # communicate is polled with a short bound during ordinary execution.
        nonlocal pending_signal
        if pending_signal is None:pending_signal=signum
    def check_cancelled():
        if pending_signal is not None:
            raise FixtureCancelled('fixture interrupted by signal '+str(pending_signal))
    try:
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGTERM, signal.SIGINT):
                old_handlers[signum] = signal.signal(signum, cancel)
        process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True)
        # The real Popen handle is assigned before a buffered signal can raise.
        # No blocked signal mask is inherited and no preexec_fn is used.
        deadline=time.monotonic()+timeout
        while True:
            check_cancelled()
            remaining=deadline-time.monotonic()
            if remaining<=0:raise subprocess.TimeoutExpired(command,timeout)
            try:
                stdout, stderr = process.communicate(timeout=min(.1,remaining))
                check_cancelled()
                return subprocess.CompletedProcess(command,process.returncode,stdout,stderr)
            except subprocess.TimeoutExpired as error:
                check_cancelled()
                if time.monotonic()>=deadline:
                    raise subprocess.TimeoutExpired(command,timeout,output=error.output,stderr=error.stderr) from None
    except BaseException:
        if process is None or process.returncode is not None:
            raise
        # The same nonthrowing handler stays installed throughout cleanup; a
        # second signal cannot interrupt the TERM/KILL/quiescence/reap sequence.
        try:
            try:os.killpg(process.pid,signal.SIGTERM)
            except ProcessLookupError:pass
            # Do not reap the leader before the final group signal: retaining
            # its PID prevents this group identifier being reused in cleanup.
            time.sleep(terminate_grace)
            try:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            _wait_owned_group_quiescent(process.pid)
            process.communicate(timeout=3)
        finally:
            # Popen.wait reaps the direct child. The kernel PID-namespace init
            # boundary removes native descendants, even if the probe's Python
            # finally block was never reached.
            if process.returncode is None:
                process.kill()
                process.wait(timeout=3)
        raise
    finally:
        for signum,handler in old_handlers.items():signal.signal(signum,handler)


def native_namespace_preflight():
    """Check the unprivileged namespace boundary and socket creation; never run the app."""
    probe = """import os, socket, sys
if (os.getuid(), os.getpid()) != (0, 1):
    sys.exit(2)
try:
    socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()
except OSError as error:
    print('AF_UNIX', error.errno)
    sys.exit(77)
print(sys.argv[1])
"""
    observation = {'capability':'mapped-root-private-namespaces'}
    try:
        proc = run_owned([*NATIVE_NAMESPACE, sys.executable, '-I', '-S', '-c', probe, PREFLIGHT_READY],
            env={'PATH':os.defpath, 'LANG':'C'}, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {**observation, 'status':'blocked', 'cause':type(error).__name__}
    words = proc.stdout.split()
    if proc.returncode == 77 and len(words) == 2 and words[0] == 'AF_UNIX' and words[1].isascii() and words[1].isdigit() and len(words[1]) <= 4:
        return {'capability':'AF_UNIX', 'status':'blocked', 'errno':int(words[1])}
    if proc.returncode or proc.stdout != PREFLIGHT_READY + '\n':
        # Capture a bounded diagnostic from unshare/our fixed probe only,
        # never from the app, account data or environment. No fallback path.
        return {**observation, 'status':'blocked', 'returncode':proc.returncode,
                'diagnostic':proc.stderr.strip()[:400]}
    return {**observation, 'status':'ready'}


def run_case(case, output):
    with tempfile.TemporaryDirectory(prefix='pair-private-') as tmp:
        root = Path(tmp) / 'root'
        root.mkdir()
        program = Path(tmp) / 'probe.py'
        program.write_text(PROBE)
        command = [*NATIVE_NAMESPACE, 'sh', '-c', NAMESPACE, 'probe', str(root),
                   str(ROOT), str(program), sys.executable, case, sys.prefix, sys.base_prefix]
        try:
            result = run_owned(command, env={'PATH':os.defpath, 'LANG':'C.UTF-8',
                'PYTHONDONTWRITEBYTECODE':'1'}, timeout=50)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {'status':'blocked', 'reason':str(exc)}
        (output / (case + '.stdout')).write_text(result.stdout)
        (output / (case + '.stderr')).write_text(result.stderr)
        if result.returncode == 77:
            return json.loads(result.stdout.splitlines()[-1])
        if result.returncode:
            return {'status':'failed','returncode':result.returncode,'stderr':result.stderr}
        return json.loads(result.stdout.splitlines()[-1])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence-dir',required=True,type=Path)
    parser.add_argument('--binding',required=True,type=Path)
    parser.add_argument('--scope',choices=('native-peer','docker-host'),default='native-peer')
    args=parser.parse_args()
    args.evidence_dir.mkdir(parents=True,exist_ok=True)
    if any(args.evidence_dir.iterdir()):
        raise ValueError('evidence directory must be empty; no stale result reuse')
    raw=args.binding.read_bytes()
    binding_hash=validate_binding(raw)
    result={'schema':SCHEMA,'scope':args.scope,'binding_sha256':binding_hash,
        'status':'blocked','full_integration_qualified':False,'source_files':source_binding(),
        'platform':platform.platform(),'cases':[],
        'limits':['No production UID10001 or Docker child-PID namespace mapping proof in mapped-root peer slice',
                  'No Docker mounts, image identity, health-port correlation or managed_deploy entrypoint proof',
                  'No versioned fallback, cleanup-failure recovery, external audit tail or ARM64 qualification']}
    if args.scope=='docker-host':
        result['reason']='Actual Docker helper driver not implemented; capabilities alone do not qualify'
        result['capabilities']={'architecture':platform.machine(),'uid':os.getuid(),'docker_binary':shutil.which('docker')}
    else:
        result['preflight']=native_namespace_preflight()
        if result['preflight']['status'] != 'ready':
            result['reason']='Required native runner capability unavailable; see preflight.capability and use an approved isolated Linux qualification runner. No candidate cases ran.'
        else:
            for case in CASES:
                observation=run_case(case,args.evidence_dir)
                record={'id':case,'binding_sha256':binding_hash,'status':observation['status'],'observations':observation}
                name=case+'.json'
                (args.evidence_dir/name).write_text(json.dumps(record,indent=2)+'\n')
                result['cases'].append({'id':case,'status':record['status'],'evidence':name})
                if record['status']=='blocked':break
            if len(result['cases'])==len(CASES) and all(x['status']=='passed' for x in result['cases']):
                result['status']='passed'
            elif any(x['status']=='failed' for x in result['cases']):result['status']='failed'
    (args.evidence_dir/'integration.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result))
    return 0 if result['status']=='passed' else 1


if __name__=='__main__':
    raise SystemExit(main())

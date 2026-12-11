"""One controlled, operator-authorized re-entry of an isolated ARM64 test fixture only.

The issuer is created by the sealed runner, NOT the app/controller. It never
starts a container. It has its own view of the disposable daemon and filesystem.
Nothing here is a release authority or an automatic-restart policy.
"""
import array
import contextlib
import hashlib
import http.client
import json
import os
import re
import secrets
import select
import socket
import stat
import subprocess
import time
from pathlib import Path


def need(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def wire(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def packet(sock, msg, fd=None):
    payload = wire(msg)
    anc = [] if fd is None else [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [fd]))]
    need(len(payload) <= 4096 and sock.sendmsg([payload], anc) == len(payload), 'incomplete packet')


def receive(sock, want_fd=False):
    sample = array.array('i')
    raw, anc, flags, _ = sock.recvmsg(4096, socket.CMSG_SPACE(sample.itemsize),
                                     getattr(socket, 'MSG_CMSG_CLOEXEC', 0))
    fds = []
    try:
        for level, typ, data in anc:
            need((level, typ) == (socket.SOL_SOCKET, socket.SCM_RIGHTS), 'unexpected ancillary')
            sample = array.array('i'); sample.frombytes(data); fds.extend(sample)
        need(raw and not flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) and
             len(fds) == int(want_fd), 'unexpected packet')
        obj = json.loads(raw)
        need(raw == wire(obj), 'noncanonical packet')
        return obj, fds.pop() if want_fd else None
    finally:
        for fd in fds:
            os.close(fd)


def mark_once(directory, name, record):
    """One fixed job slot, not an unbounded caller-selected operation key."""
    need(name in ('original', 'issued', 'spent-for-launch') and directory.is_dir(), 'unexpected record slot')
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(directory / name, flags, 0o400)
    with os.fdopen(fd, 'wb') as out:
        out.write(wire(record)); out.flush(); os.fsync(out.fileno())
    d = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(d)
    finally:
        os.close(d)


def spend_for_launch(directory, grant, now):
    # A returned message is not reusable even if creation/start or acknowledgement fails.
    need(type(now) is int and type(grant['expires_at']) is int and now<grant['expires_at']<=now+91,
         'expired or implausible grant')
    recorded=directory/'issued'
    st=recorded.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o400 and
         st.st_uid==directory.stat().st_uid and st.st_size<=2048 and recorded.read_bytes()==wire(grant),
         'grant not issued by this isolated controller host')
    mark_once(directory,'spent-for-launch',grant)


def worker_lock_witness(pid, data, expected_uid=10001):
    """Read exact kernel FLOCK owner, mode and inode. File presence is not enough."""
    lock = (data / 'worker.lock').lstat()
    need(stat.S_ISREG(lock.st_mode) and lock.st_nlink == 1 and lock.st_uid == expected_uid,
         'unexpected worker lock file')
    holds = []
    for line in Path('/proc/locks').read_text().splitlines():
        fields = line.split()
        if len(fields) != 8 or fields[1] != 'FLOCK':
            continue
        maj, minor, ino = fields[5].split(':')
        if (int(maj,16), int(minor,16), int(ino)) == (os.major(lock.st_dev), os.minor(lock.st_dev), lock.st_ino):
            holds.append(fields[2:5] + fields[6:8])
    need(holds == [['ADVISORY', 'WRITE', str(pid), '0', 'EOF']], 'worker lock not held by committed PID')


def health_after_commit(pid, pidfd, data, identity_guard):
    """No proxy, redirect, Docker exec or pre-COMMIT cached result."""
    return _sample_worker(pid, pidfd, data, identity_guard, 8078, '00000000', 10001)


def _sample_worker(pid, pidfd, data, identity_guard, port, bind_hex, expected_uid):
    def attest():
        identity_guard()
        need(fd_live_pid(pidfd) == pid, 'authenticated peer retired')
        worker_lock_witness(pid, data, expected_uid)
        # The published host port is bound to this exclusive, attested bridge.
        # Verify the listener behind that binding is actually held by the same process.
        entries=Path('/proc',str(pid),'net/tcp').read_text().splitlines()[1:]
        listeners=[f[9] for line in entries if (f:=line.split()) and f[1]==f'{bind_hex}:{port:04X}' and f[3]=='0A']
        need(len(listeners)==1 and listeners[0].isdigit(), 'ambiguous fixture listener')
        wanted='socket:['+listeners[0]+']'
        targets=[]
        for fd in Path('/proc',str(pid),'fd').iterdir():
            try: targets.append(os.readlink(fd))
            except FileNotFoundError: pass
        need(wanted in targets,'listener not owned by authenticated process')
    attest()
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        conn.request('GET', '/healthz', headers={'Connection': 'close'})
        r = conn.getresponse()
        need(r.status == 200 and r.getheader('Content-Type', '').split(';')[0].strip() == 'application/json',
             'replacement did not serve JSON health')
        data_raw = r.read(513)
        need(0 < len(data_raw) <= 512, 'unbounded health body')
        def unique(pairs):
            result = dict(pairs); need(len(result) == len(pairs),'duplicate health key'); return result
        body = json.loads(data_raw.decode('utf-8'), object_pairs_hook=unique)
        need(type(body) is dict and set(body) == {'status','worker','deferred_workspaces'} and
             body['status'] == 'ok' and body['worker'] == 'ready' and
             type(body['deferred_workspaces']) is int and body['deferred_workspaces'] == 0,
             'worker not ready after commit')
    finally:
        conn.close()
    attest()


def fd_live_pid(fd):
    values = [row[1] for line in Path('/proc/self/fdinfo',str(fd)).read_text().splitlines()
              if (row := line.split()) and row[0] == 'Pid:']
    need(len(values)==1 and values[0].isdigit() and int(values[0]) > 1, 'pidfd not live')
    return int(values[0])


def broker(stream_fd, expected_iid):
    """One issuer for the job; caller supplies an authenticated pidfd, never a launch command."""
    need(os.getuid()==0 and os.environ.get('CI_FIXTURE_RUNNER')=='github-hosted-arm64'
         and re.fullmatch(r'sha256:[a-f0-9]{64}', expected_iid), 'isolated job only')
    facts_file=Path('/run/cutline-fixture-facts.json'); facts=json.loads(facts_file.read_bytes())
    dock='/run/docker.sock'; store=Path('/run/controlled-reentry-authority')
    store.mkdir(mode=0o700)  # existing authority means uncertain prior attempt
    def docker(*args):
        st=os.stat(dock)
        need(stat.S_ISSOCK(st.st_mode) and st.st_uid==0 and [st.st_dev,st.st_ino] == facts['socket']
             and all(os.stat(f'/proc/self/ns/{ns}').st_ino == inode for ns,inode in facts['private'].items())
             and Path(f"/proc/{facts['daemon']}/stat").read_text().rsplit(')',1)[1].split()[19] == facts['start'],
             'private daemon identity drift')
        return subprocess.check_output(['/usr/bin/docker','--host','unix://'+dock,*args],
                                       stdin=subprocess.DEVNULL,text=True,timeout=8).strip()
    with socket.socket(fileno=stream_fd) as sock:
        sock.settimeout(140)
        witness, pfd=receive(sock, True)
        with contextlib.ExitStack() as cleanup:
            cleanup.callback(os.close, pfd)
            need(type(witness) is dict and set(witness)=={'job','cid','source','original','receipt','baseline','media'},'witness shape')
            for name,n in [('job',32),('cid',64),('source',64),('original',32),('receipt',64),('baseline',64),('media',64)]:
                need(isinstance(witness[name],str) and re.fullmatch('[a-f0-9]{'+str(n)+'}',witness[name]), 'invalid witness field')
            cid,job=witness['cid'],witness['job']; vol='cutline-ci-'+job+'-data'
            vroot=Path('/var/lib/docker/volumes')/vol/'_data'
            def volume():
                row=json.loads(docker('volume','inspect',vol))[0]
                need(row['Name']==vol and row['Driver']=='local' and row['Labels']=={'cutline.fixture.job':job}
                     and row['Mountpoint']==str(vroot) and vroot.resolve()==vroot, 'foreign fixture volume')
                s=vroot.stat()
                return [s.st_dev,s.st_ino]
            def readers():return docker('ps','--no-trunc','--filter','volume='+vol,'--format','{{.ID}}')
            def row():return json.loads(docker('container','inspect',cid))[0]
            orig=row(); pid=fd_live_pid(pfd); vs=volume(); started=orig['State']['StartedAt']
            need(orig['Id']==cid and orig['Image']==expected_iid and orig['Name']=='/cutline-ci-'+job+'-candidate'
                 and orig['Config']['Labels'].get('cutline.fixture.job')==job and orig['State']['Pid']==pid
                 and orig['State']['Status']=='running' and orig['HostConfig']['RestartPolicy']['Name']=='no'
                 and orig['RestartCount']==0 and readers()==cid,'not original sole worker')
            need(Path('fixture-source.digest').read_text().strip()==witness['source'], 'source identity mismatch')
            tickets=[m for m in orig['Mounts'] if m['Destination']=='/run/cutline-managed']
            need(len(tickets)==1 and tickets[0]['Type']=='bind' and tickets[0]['RW'] is False, 'missing bound original ticket')
            folder=Path(tickets[0]['Source']); t=folder/'ticket.json'
            need(folder.resolve()==folder and folder.is_relative_to('/run') and t.lstat().st_uid==0 and
                 stat.S_ISREG(t.lstat().st_mode) and t.lstat().st_nlink==1 and stat.S_IMODE(t.lstat().st_mode)==0o444 and t.stat().st_size<4096,'unsafe ticket')
            doc=t.read_bytes(); tkt=json.loads(doc)
            need(hashlib.sha256(doc).hexdigest()==witness['receipt'] and tkt['invocation_id']==witness['original']
                 and tkt['authority_id']==job and tkt['source_sha256']==witness['source']
                 and tkt['candidate_id']=='fixture-local-config:'+expected_iid, 'ticket does not bind fixture')
            worker_lock_witness(pid,vroot)
            origin=dict(**witness,iid=expected_iid,pid=pid,start=started,volume=vs)
            mark_once(store,'original',origin); packet(sock,'watching')
            watch=select.poll();watch.register(pfd,select.POLLIN)
            need(any(f==pfd and flags&select.POLLIN for f,flags in watch.poll(90000)), 'no exit observed')
            deadline=time.monotonic()+10
            while True:
                end=row(); state=end['State']
                need(end['Id']==cid and end['Image']==expected_iid and state['StartedAt']==started and
                     end['RestartCount']==0 and not state['Restarting'],'original replaced')
                if state['Status']=='exited':break
                need(state['Status']=='running' and time.monotonic()<deadline,'unconfirmed terminal state');time.sleep(.25)
            need(state['ExitCode']==137 and not state['OOMKilled'] and state['Pid']==0 and readers()==''
                 and volume()==vs, 'uncertain retirement')
            packet(sock,'exit-witnessed')
            req,_=receive(sock)
            need(req=={'retired':cid,'baseline':witness['baseline'],'media':witness['media']}
                 and docker('ps','-a','--no-trunc','--filter','id='+cid,'--format','{{.ID}}')==''
                 and readers()=='' and volume()==vs, 'retirement/settled baseline not established')
            # Single-use grant is spent *before* publication. An ambiguous reply cannot justify relaunch.
            invocation=secrets.token_hex(16); need(invocation!=witness['original'],'invocation reuse')
            need(re.fullmatch('sha256:[a-f0-9]{64}',facts['manifest']), 'manifest absent')
            grant={'manifest':facts['manifest'],'invocation':invocation,'origin':hashlib.sha256(wire(origin)).hexdigest(),
                   'for_cid':cid,'iid':expected_iid,'volume':vs,'source':witness['source'],
                   'expires_at':int(time.time())+90}
            mark_once(store,'issued',grant); packet(sock,grant)
            # End immediately: no second issue on this authority or after a lost response.


if __name__ == '__main__':
    import sys
    need(len(sys.argv)==3 and sys.argv[1].isdecimal(), 'unexpected issuer arguments')
    broker(int(sys.argv[1]), sys.argv[2])

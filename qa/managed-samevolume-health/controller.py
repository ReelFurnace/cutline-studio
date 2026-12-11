"""Disposable one-shot CI job only. Positive fixture app; NOT native release identity/rollback."""
import fcntl,hashlib,json,os,re,runpy,secrets,socket,stat,subprocess,sys,tempfile,time
from pathlib import Path
from contextlib import ExitStack

def require(value,msg):
    if not value: raise RuntimeError(msg)
# linux UAPI asm-generic/socket.h SO_PEERPIDFD=77 since 6.5, used by arm64.
# We fail closed on ENOPROTOOPT/EINVAL/etc.; never create a pidfd from a numeric PID.
def fd_pid(fd):
    values=[line.split()[1] for line in Path('/proc/self/fdinfo',str(fd)).read_text().splitlines() if line.startswith('Pid:')]
    require(len(values)==1 and values[0].isdigit() and int(values[0])>1,'no live kernel peer identity')
    return int(values[0])

class PinnedAccept:
    def __init__(self,listener,stack,launch_pid):
        self.listener,self.stack,self.launch_pid=listener,stack,launch_pid
        self.fd=None
    def settimeout(self,t):self.listener.settimeout(t)
    def accept(self):
        import struct
        peer,address=self.listener.accept()
        try:
            require(self.fd is None and peer.family==socket.AF_UNIX and
                    peer.getsockopt(socket.SOL_SOCKET,socket.SO_TYPE)==socket.SOCK_STREAM,'unexpected peer')
            require(getattr(socket,'SO_PEERPIDFD',77)==77,'unsupported socket ABI')
            fd=peer.getsockopt(socket.SOL_SOCKET,77)
            self.stack.callback(os.close,fd)
            os.set_inheritable(fd,False)
            pid,uid,_=struct.unpack('3i',peer.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize('3i')))
            require(uid==10001 and pid==fd_pid(fd)==self.launch_pid(),'kernel peer differs from candidate')
            self.fd=fd
            return peer,address
        except BaseException:
            peer.close();raise

def observe_postcommit(phase,identity,guard,volume_users,port_reserved,snapshot_ok,*,cid,authenticated,pfd):
    """Only a live isolated commit may call this. A pidfd, not a bare PID/name, is signalled."""
    import select,signal
    require(phase=='paired-commit-returned' and re.fullmatch(r'[0-9a-f]{64}',cid),'missing committed fixture')
    guard()
    row=identity()
    require((row['id'],row['pid'],row['start'])==authenticated and row['status']=='running' and row['restart']=='no' and row['n']==0 and not row['oom']
            and row['pid']>1 and row['id']==cid and volume_users()==cid,'target no longer sole live owner')
    require(type(pfd) is int and fd_pid(pfd)==row['pid'],'kernel peer no longer live')
    watch=select.poll();watch.register(pfd,select.POLLIN)
    guard();require(identity()==row and not watch.poll(0) and volume_users()==cid,'pinned target changed')
    require(fd_pid(pfd)==row['pid'],'stale Docker PID after authenticated peer exit')
    signal.pidfd_send_signal(pfd,signal.SIGKILL)
    require(any(fd==pfd and events & select.POLLIN for fd,events in watch.poll(12000)),'pinned process did not exit')
    deadline=time.monotonic()+10
    while True:
        guard();r=identity()
        require((r['id'],r['start'],r['restart'],r['n'])==(cid,row['start'],'no',0),'candidate restarted or replaced')
        if r['status']=='exited':break
        require(r['status']=='running' and time.monotonic()<deadline,'exit status unavailable');time.sleep(.2)
    require(r['code']==137 and r['pid']==0 and not r['oom'] and not volume_users(),'unexpected terminal state')
    port_reserved()
    end=time.monotonic()+20
    samples=0
    while True:
        guard();require(identity()==r and not volume_users(),'replacement appeared during observation')
        samples+=1
        if time.monotonic()>=end:break
        time.sleep(.75)
    require(samples>=4,'insufficient samples')
    port_reserved();snapshot_ok()
    guard();require(identity()==r and not volume_users(),'post-snapshot identity changed')

def runtime_port_shape(raw):
    """Never emit IPs, arbitrary field names/values or raw inspection data."""
    try: value=json.loads(raw)
    except (TypeError,ValueError): return 'invalid-json'
    if not isinstance(value,dict): return 'non-object'
    if '8078/tcp' not in value: return 'missing-8078'
    if set(value)!={'8078/tcp'}: return 'extra-port-keys'
    rows=value['8078/tcp']
    if rows is None:return '8078-null'
    if not isinstance(rows,list):return '8078-wrong-type'
    if not rows:return '8078-empty'
    return 'exact-loopback' if rows==[{'HostIp':'127.0.0.1','HostPort':'8078'}] else 'unexpected-bindings'

def health_http(status):
    return 'http-'+str(status) if type(status) is int and status in (200,301,302,303,307,308,400,401,403,404,429,500,502,503,504) else 'http-other'
def health_transport(exc):
    import errno
    from urllib.error import URLError
    if isinstance(exc,URLError):exc=exc.reason
    if isinstance(exc,(TimeoutError,socket.timeout)):return 'timeout'
    code=getattr(exc,'errno',None)
    return {errno.ECONNREFUSED:'refused',errno.ECONNRESET:'reset',errno.ENETUNREACH:'unreachable',errno.EHOSTUNREACH:'unreachable',errno.ETIMEDOUT:'timeout'}.get(code,'transport-other')
# No stdio secrets, body reads, redirects, keys, filesystem reads or control messages.
INNER_PROBE="""import http.client,socket,errno,os
assert os.getuid()==10001
c=http.client.HTTPConnection('127.0.0.1',8078,timeout=1)
try:
 c.request('GET','/healthz',headers={'Connection':'close'});s=c.getresponse().status
 print('http-'+str(s) if s in (200,301,302,303,307,308,400,401,403,404,429,500,502,503,504) else 'http-other')
except (TimeoutError,socket.timeout):print('timeout')
except OSError as e:print({errno.ECONNREFUSED:'refused',errno.ECONNRESET:'reset',errno.ETIMEDOUT:'timeout'}.get(e.errno,'transport-other'))
except http.client.HTTPException:print('transport-other')
finally:c.close()
"""
def measured_verification(verify,probe,supplement):
    # Primary acceptance remains EXACTLY verify(probe); secondary measurement cannot authorize anything.
    import threading
    counters={}; lock=threading.Lock(); report={'inside':'not-requested'}
    thread=None
    def measure():
        try:value=supplement()
        except Exception:value='supplement-unavailable'
        with lock:report['inside']=value
    def note(route,value):
        nonlocal thread
        if route!='/healthz':return
        counters[value]=counters.get(value,0)+1
        if value!='http-200' and thread is None:
            try:
                with lock:report['inside']='in-progress'
                thread=threading.Thread(target=measure,daemon=True);thread.start()
            except Exception:
                thread=None
                with lock:report['inside']='supplement-unavailable'
    def wrapped(route):
        try:value=probe(route)
        except Exception as exc:
            note(route,health_transport(exc));raise
        note(route,health_http(value));return value
    try:return verify(wrapped)
    finally:
        if counters and set(counters)!={'http-200'}:
            with lock:
                safe={'outside':dict(counters),'inside':report['inside']}
            print('FIXTURE_HEALTH_DIAGNOSTIC '+json.dumps(safe,sort_keys=True),flush=True)

def main(candidate,verifier,channel_fd):
    require(os.geteuid()==0 and os.environ['CI_FIXTURE_RUNNER']=='github-hosted-arm64','host lease')
    # -I ignores ambient import path; read only hash-pinned sibling validation code.
    seal=Path(__file__).with_name('sealed_runner.py').read_bytes()
    require(hashlib.sha256(seal).hexdigest()=='3c83fbf466a4a882c8cabc73ecdbe2a3d12a6fde81b0db5952e7c6b95db3177c','network verifier changed')
    n={'__name__':'_fixture_net', '__file__':str(Path(__file__).with_name('sealed_runner.py'))};exec(compile(seal,'fixture_net','exec'),n)
    verify_net=n['verify_network']
    require(os.readlink('/proc/self/ns/net')==os.readlink('/proc/1/ns/net') and
            Path('/proc/1/cmdline').read_bytes().split(b'\0')[1:3]==[b'-I',os.fsencode(str(Path(__file__).with_name('sealed_runner.py')))],'not sealed runner')
    verify_net()
    root=Path('/run'); require(root.stat().st_uid==0 and not root.is_symlink(),'root')
    dock='/var/run/docker.sock'
    require(stat.S_ISSOCK(os.stat(dock).st_mode) and os.stat(dock).st_uid==0,'daemon socket')
    facts=n['read_facts']();tail=n['audited_tail']();expected_bridge=''
    def route_guard():
        verify_net(expected_bridge);return True
    verify_inner=tail['inner_guard'](host_namespaces=facts['outer'],private_namespaces=facts['private'],
                 socket_identity=tuple(facts['socket']),daemon_pid=facts['daemon'],daemon_starttime=facts['start'],
                 private_bridge_check=route_guard)
    def d(*a,stdin=None):
        require(verify_inner() is True,'daemon/namespace/route attestation changed')
        return subprocess.check_output(['/usr/bin/docker','--host','unix://'+dock,*a],input=stdin,text=True,timeout=120).strip()
    def quoted(x):return hashlib.sha256(x).hexdigest()
    def label(kind,obj):return d(kind,'inspect','--format','{{index .Labels "cutline.fixture.job"}}',obj)
    engine_version=d('version','--format','{{.Server.Version}}')
    require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+.][A-Za-z0-9_.-]+)?',engine_version),'unknown engine version')
    print('Docker Server:',engine_version,flush=True)
    security=d('info','--format','{{json .SecurityOptions}}')
    sec={v.split(',')[0] for v in json.loads(security)}
    require('name=seccomp' in sec and sec<={'name=seccomp','name=cgroupns','name=apparmor','name=selinux'},'daemon security')
    for iid in (candidate,verifier):
        require(re.fullmatch('sha256:[a-f0-9]{64}',iid) and d('image','inspect','--format','{{.Id}} {{.Os}}/{{.Architecture}} {{.Config.User}}',iid)==iid+' linux/arm64 10001:10001','image identity')
    require(candidate!=verifier,'fixture image separation')
    helper=Path('deploy/node404/deploy-cutline').read_bytes()
    require(quoted(helper)=='ea4f12c5ade0239fac184d372aadf984836eeaa06ed9259c69c2aedb3e044003','pinned read-only seam')
    h={'__name__':'_isolated_ci_'};exec(compile(helper,'pinned_fixture_helper','exec'),h)
    job=secrets.token_hex(16);name='cutline-ci-'+job;v=name+'-data';network=name+'-bridge';owned='cutline.fixture.job='+job
    safe=['--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--user','10001:10001']
    with socket.socket() as test:test.bind(('127.0.0.1',8078))
    with ExitStack() as ex:
        tmp=Path(ex.enter_context(tempfile.TemporaryDirectory(prefix='cutline-ci-',dir='/run')));tmp.chmod(0o755)
        require(d('volume','ls','--filter','name='+v,'--format','{{.Name}}')=='','volume collision')
        require(d('volume','create','--driver','local','--label',owned,v)==v,'volume create')
        require(label('volume',v)==job,'volume owner')
        data=Path(d('volume','inspect','--format','{{.Mountpoint}}',v))
        require(data==Path('/var/lib/docker/volumes')/v/'_data' and data.resolve()==data,'volume source')
        ident=lambda p:(p.stat().st_dev,p.stat().st_ino)
        dataid=ident(data)
        # Register cleanup only after capturing the mountpoint object. Refuse on
        # any changed path/label/inode, even if an identically named replacement exists.
        def clean_volume():
            volume_check()
            require(os.path.samestat(os.fstat(pinfd),data.lstat()),'pinned volume root replaced')
            d('volume','rm',v)
        pinfd=os.open(data,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
        ex.callback(os.close,pinfd)
        require((os.fstat(pinfd).st_dev,os.fstat(pinfd).st_ino)==dataid,'initial volume pin')
        marker=secrets.token_hex(32);key=secrets.token_hex(32)
        authority=runpy.run_path(str(Path(__file__).with_name('reentry_authority.py')))
        issuer=ex.enter_context(socket.socket(fileno=int(channel_fd)));issuer.settimeout(140)
        media=runpy.run_path(str(Path(__file__).with_name('media_evidence.py')))
        def volume_check():
            require(label('volume',v)==job and ident(data)==dataid and d('volume','inspect','--format','{{.Driver}} {{.Scope}} {{.Mountpoint}}',v)==f'local local {data}','volume drift')
        ex.callback(clean_volume)
        def helper_run(*args,ro,inp=None):
            volume_check()
            scratch=['--tmpfs','/tmp:rw,noexec,nosuid,nodev,size=128m,mode=1777'] if ro else []
            return d('run','--rm','-i','--network','none',*safe,*scratch,'--mount','type=volume,src='+v+',dst=/data'+(',readonly' if ro else ''),verifier,*args,stdin=inp)
        # Seeder runs with same UID, fake credentials and blocked networking. Root-owned external snapshot key never enters application container.
        helper_run('python','-c',"from pathlib import Path;import os,sys;sys.path.insert(0,'/app');from idle_case import run;p=Path('/data');assert not list(p.iterdir());t=p/'seed';run(t,'seed');[(x.rename(p/x.name)) for x in t.iterdir()];t.rmdir();(p/'.rollback-fixture-id').write_text(sys.stdin.read())",ro=False,inp=marker)
        def stopped_volume():
            volume_check()
            require(os.path.samestat(os.fstat(pinfd),data.lstat()),'snapshot volume root changed')
            require(d('ps','--no-trunc','--filter','volume='+v,'--format','{{.ID}}')=='','snapshot requires stopped volume')
        def snap():
            stopped_volume()
            try:
                return helper_run('python','/app/protected_snapshot.py','/data',ro=True,inp=json.dumps(dict(key=key,marker=marker)))
            finally:
                stopped_volume()
        # Real local FFmpeg shot in its original run directory, referenced by the settled step row.
        seed=json.loads(helper_run('python','/app/seed_media.py',ro=False))
        require(type(seed) is dict and set(seed)=={'run','sha256'} and re.fullmatch(
            r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',seed['run']) and
            re.fullmatch('[0-9a-f]{64}',seed['sha256']),'unexpected seeded artifact')
        mp=data/seed['run']
        mfd=os.open(mp,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC);ex.callback(os.close,mfd)
        def media_snap():
            stopped_volume();require(os.path.samestat(os.fstat(mfd),mp.lstat()), 'media tree replaced')
            sample=media['capture'](mfd);stopped_volume()
            require(os.path.samestat(os.fstat(mfd),mp.lstat()),'media path no longer names pinned tree')
            return sample
        original_media=media_snap()
        expected_digest=seed['sha256']
        require(dict(original_media.items)[('shot-1.mp4',)].digest==expected_digest,'fixture media seed')
        base=snap();require(re.fullmatch('[0-9a-f]{64}',base),'snapshot missing')
        bridge='brci'+job[:10];verify_net();expected_bridge=bridge
        netid=d('network','create','--driver','bridge','--opt','com.docker.network.bridge.name='+bridge,'--opt','com.docker.network.bridge.gateway_mode_ipv4=nat','--label',owned,network);require(re.fullmatch('[0-9a-f]{64}',netid),'network id')
        def net_check():
            verify_net(bridge)
            require(label('network',netid)==job and d('network','inspect','--format','{{.Id}} {{.Internal}} {{.Driver}} {{index .Options "com.docker.network.bridge.name"}} {{.EnableIPv6}}',netid)==f'{netid} false bridge {bridge} false','network drift')
        def clean_net():net_check();d('network','rm',netid)
        ex.callback(clean_net);net_check()
        cfg=tmp/'controls';cfg.mkdir(mode=0o755)
        fold=cfg/'reader';fold.mkdir(mode=0o755)
        floor=fold/'reader-floor.json';floor.write_bytes(h['encoded'](dict(schema_version='cutline.reader-authority.v1',authority_id=job,generation=1,required_contracts=['cutline.execution.v1'])))
        release=cfg/'release';owner=cfg/'owner';outer=cfg/'outer'
        for p in (release,owner,outer):p.touch(mode=0o644)
        out=ex.enter_context(outer.open('rb'));fcntl.flock(out,fcntl.LOCK_EX|fcntl.LOCK_NB)
        g=ex.enter_context(release.open('rb'));gate=h['ManagedGate'](g.fileno(),release);gate.acquire()
        codehash=Path('fixture-source.digest').read_text().strip()
        def run_slot(slot, first, invocation):
            sess=cfg/('original' if first else 'replacement');sess.mkdir(mode=0o755)
            require(gate.held,'no exclusive admission authority for controlled slot')
            if not first:
                require(invocation==grant['invocation'],'invocation/grant mismatch')
                authority['spend_for_launch'](Path('/run/controlled-reentry-authority'),grant,int(time.time()))
            listener=slot.enter_context(socket.socket(socket.AF_UNIX,socket.SOCK_STREAM));ctrl=sess/'control.sock';listener.bind(str(ctrl));ctrl.chmod(0o622);listener.listen(1)
            paths=dict(data=data,owner=owner,release=release,authority=floor,control=ctrl)
            # Source digest is independently computed on the exact patched build tree by the workflow; app re-checks it.
            codehash=Path('fixture-source.digest').read_text().strip();require(re.fullmatch('[0-9a-f]{64}',codehash),'source digest')
            imagepin=sess/'fixture-image-id';imagepin.write_bytes(candidate.encode());imagepin.chmod(0o444)
            pins={k:h['pinned'](p,k) for k,p in paths.items()}
            doc=h['encoded'](dict(schema='cutline.managed-launch.v1',invocation_id=invocation,candidate_id='fixture-local-config:'+candidate,source_sha256=codehash,expires_at=int(time.time())+115 if first else grant['expires_at'],authority_id=job,generation=1,authority_sha256=quoted(floor.read_bytes()),contracts=['cutline.execution.v1'],pins=pins))
            ticket=sess/'ticket.json';ticket.write_bytes(doc);ticket.chmod(0o444)
            mounts=[(release,h['GATE_TARGET']),(owner,h['M_OWNER']),(fold,h['M_READER']),(sess,h['M_LAUNCH'])]
            args=[]
            for src,dst in mounts:args+=['--mount',f'type=bind,src={src},dst={dst},readonly,bind-propagation=rprivate']
            flags={**h['M_OFF'],'CUTLINE_REQUIRE_EXISTING_DATA':'1','CUTLINE_LIFECYCLE_MODE':'managed','CUTLINE_MANAGED_LAUNCH':'/run/cutline-managed/ticket.json','CUTLINE_ADMISSION_LOCK':h['GATE_TARGET'],'CUTLINE_OWNER_PASSWORD':'synthetic-fixture-only-not-a-secret'}
            for k,val in flags.items():args+=['--env',k+'='+val]
            cname=name+('-candidate' if first else '-replacement')
            cid=d('create','--name',cname,'--label',owned,*safe,'--init=false','--restart=no','--network',network,'--publish','127.0.0.1:8078:8078','--tmpfs','/tmp:rw,nosuid,nodev','--mount',f'type=volume,src={v},dst=/data',*args,candidate)
            require(re.fullmatch('[0-9a-f]{64}',cid),'cid')
            def f(c,fmt):
                require(c==cid,'foreign container');return d('container','inspect','--format',fmt,c)
            def lookup():return d('container','ls','--no-trunc','--all','--filter','name=^/'+cname+'$','--format','{{.ID}}')
            def own():require(lookup()==cid and f(cid,'{{index .Config.Labels "cutline.fixture.job"}}')==job and f(cid,'{{.Image}}')==candidate,'container drift')
            def remove():own();d('rm','-f',cid)
            slot.callback(remove);own()
            pub=h['_validate_prestart'](cid,candidate,candidate,mounts,data,security_json=security,lookup=lookup,inspect_field=f)
            require(pub==(('127.0.0.1','8078'),),'publication')
            def check():
                if not first:require(int(time.time())<grant['expires_at'],'fixture authority expired')
                own();net_check();volume_check()
                require(all(h['pinned'](p,k)==pins[k] for k,p in paths.items()) and ticket.read_bytes()==doc and imagepin.read_bytes()==candidate.encode(),'protected inputs changed')
            def pid():
                net_check();own();require(f(cid,'{{.State.Running}}')=='true','candidate not running')
                observed=f(cid,'{{json .NetworkSettings.Ports}}')
                result=runtime_port_shape(observed)
                if result!='exact-loopback': print('Runtime port projection:',result,flush=True)
                require(h['_validated_managed_ports'](observed)==pub,'endpoint drift')
                require(json.loads(f(cid,'{{json .NetworkSettings.Networks}}'))[network]['NetworkID']==netid and len(json.loads(f(cid,'{{json .NetworkSettings.Networks}}')))==1,'network binding')
                x=int(f(cid,'{{.State.Pid}}'));require(x>0,'no PID');return x
            authenticated=[]
            def health():
                before=pid();started=f(cid,"{{.State.StartedAt}}")
                def supplement():
                    # Docker exec is read-only code as the existing UID, on the same CID. No host nsenter or root probe.
                    # Use independent bounded lookups and verify exact immutable process lifetime on BOTH sides.
                    prefix=['/usr/bin/docker','--host','unix://'+dock]
                    def bounded(args):
                        if verify_inner() is not True:return None
                        r=subprocess.run([*prefix,*args],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL,text=True,timeout=3)
                        return r.stdout.strip() if r.returncode==0 and len(r.stdout)<512 else None
                    fmt='{{.Id}} {{.Image}} {{.State.Running}} {{.State.Pid}} {{.State.StartedAt}} {{index .Config.Labels "cutline.fixture.job"}}'
                    def identity():
                        row=bounded(['container','inspect','--format',fmt,cid])
                        if row is None:return None
                        parts=row.split()
                        if len(parts)!=6 or parts[:4]!=[cid,candidate,'true',str(before)] or parts[-1]!=job:return None
                        return tuple(parts)
                    initial=identity()
                    if initial is None:return 'candidate-not-running-or-changed'
                    raw=bounded(['exec','--user','10001:10001',cid,'python','-I','-B','-c',INNER_PROBE])
                    if identity()!=initial:return 'candidate-not-running-or-changed'
                    allowed={'http-other','refused','reset','timeout','transport-other'}|{health_http(i) for i in (200,301,302,303,307,308,400,401,403,404,429,500,502,503,504)}
                    return raw if raw in allowed else 'supplement-unavailable'
                measured_verification(lambda fn:h['verify'](h['M_OFF'],probe_fn=fn),h['direct_managed_probe'],supplement)
                require(pid()==before and f(cid,'{{.State.StartedAt}}')==started,'wrong responder')
                authenticated.append((cid,before,started))
            def before_start():
                check(); require(f(cid,'{{.State.Status}}')=='created' and
                        f(cid,'{{.HostConfig.NetworkMode}}')==network,'created network mode mismatch')
                networks=json.loads(f(cid,'{{json .NetworkSettings.Networks}}'))
                require(type(networks) is dict and set(networks)=={network},'unexpected or absent created attachment')
                # Docker may not populate the NetworkID until start. The sole prestart
                # endpoint name must independently resolve to the same immutable bridge.
                require(networks[network].get('NetworkID') in ('',netid) and
                        d('network','inspect','--format','{{.Id}} {{.Internal}} {{index .Labels "cutline.fixture.job"}}',network)
                        == f'{netid} false {job}', 'created endpoint does not resolve to pinned bridge')
                mounts_actual=json.loads(f(cid,'{{json .Mounts}}'))
                target=[m for m in mounts_actual if m.get('Destination')=='/data']
                require(len(target)==1 and target[0].get('Type')=='volume' and
                        target[0].get('Name')==v and target[0].get('Driver')=='local' and
                        target[0].get('Source')==str(data) and target[0].get('RW') is True,
                        'prestart data mount mismatch')
                volume_check();net_check();own()
            before_start();d('start',cid)
            peer_listener=PinnedAccept(listener,slot,pid)
            h['paired_session'](peer_listener,uid=10001,peer_pid=pid,gate=gate,check=check,health=health,invocation=invocation,digest=quoted(doc),deadline=time.monotonic()+92)
            def identity():
                own();raw=f(cid,'{{.Id}} {{.State.Status}} {{.State.Pid}} {{.State.StartedAt}} {{.State.ExitCode}} {{.State.OOMKilled}} {{.HostConfig.RestartPolicy.Name}} {{.RestartCount}} {{.State.Restarting}}')
                a=raw.split();require(len(a)==9 and a[5] in ('true','false') and a[8]=='false','unexpected inspect shape')
                return dict(id=a[0],status=a[1],pid=int(a[2]),start=a[3],code=int(a[4]),oom=a[5]=='true',restart=a[6],n=int(a[7]))
            def port_released():
                with socket.socket() as s:
                    s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',8078));s.listen(1)
            def snapshot_check():require(snap()==base,'WAL-aware protected fixture changed after process death')
            def committed_guard():
                check()
                require((cid,pid(),f(cid,'{{.State.StartedAt}}'))==authenticated[0] and
                        d('ps','--no-trunc','--filter','volume='+v,'--format','{{.ID}}')==cid,
                        'replacement not sole committed worker')
            live=identity();require(authenticated==[(cid,live['pid'],live['start'])],'authenticated peer changed after COMMIT')
            authority['health_after_commit'](live['pid'],peer_listener.fd,data,committed_guard)
            if first:
                authority['packet'](issuer,dict(job=job,cid=cid,source=codehash,original=invocation,
                    receipt=quoted(doc),baseline=base,media=expected_digest),peer_listener.fd)
                require(authority['receive'](issuer)[0]=='watching','no independent live witness')
                observe_postcommit('paired-commit-returned',identity,check,
                    lambda:d('ps','--no-trunc','--filter','volume='+v,'--format','{{.ID}}'),
                    port_released,snapshot_check,cid=cid,authenticated=authenticated[0],pfd=peer_listener.fd)
                require(authority['receive'](issuer)[0]=='exit-witnessed','no independent exit witness')
            else:
                require(cid!=original_cid and invocation!=original_invocation,'replacement reused original identity')
                committed_guard()
                # Deliberate bounded teardown after a committed healthy replacement, not a second incident.
                d('stop','--time','10',cid)
                final=identity()
                require(final['status']=='exited' and final['start']==live['start'] and final['pid']==0 and
                        final['restart']=='no' and final['n']==0 and final['code']==0 and not final['oom'],'uncertain replacement teardown')
                port_released()
            return cid
        original_invocation=secrets.token_hex(16)
        with ExitStack() as a:
            original_cid=run_slot(a,True,original_invocation)
        gate.acquire();stopped_volume()
        require(snap()==base and media_snap()==original_media,'original evidence before recovery')
        authority['packet'](issuer,dict(retired=original_cid,baseline=base,media=expected_digest))
        grant=authority['receive'](issuer)[0]
        require(type(grant) is dict and set(grant)=={'invocation','origin','for_cid','iid','volume','source','manifest','expires_at'}
                and re.fullmatch('[0-9a-f]{32}',grant['invocation']) and re.fullmatch('[0-9a-f]{64}',grant['origin'])
                and grant['invocation']!=original_invocation and grant['for_cid']==original_cid
                and grant['manifest']==facts['manifest'] and grant['iid']==candidate and grant['source']==codehash and grant['volume']==list(dataid)
                and type(grant['expires_at']) is int and time.time()<grant['expires_at']<=time.time()+91,
                'wrong recovery scope')
        # No retransmission or second replacement if create/start/ack fails.
        with ExitStack() as b:
            replacement_cid=run_slot(b,False,grant['invocation'])
        gate.acquire();stopped_volume()
        require(replacement_cid!=original_cid and snap()==base and media_snap()==original_media,
                're-entry changed protected state')
        print('CONTROLLED_FIXTURE_REENTRY_OK: authenticated original death and retirement, one fresh issuer grant, '
              'same image and original volume, replacement COMMITTED, post-commit worker lock and direct ready health, '
              'unchanged stopped logical records and media. No automatic restart, canary dispatch or release qualification.',
              flush=True)
if __name__=='__main__':main(*sys.argv[1:])

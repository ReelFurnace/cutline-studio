"""Disposable one-shot CI job only. Positive fixture app; NOT native release identity/rollback."""
import fcntl,hashlib,json,os,re,runpy,secrets,socket,stat,subprocess,sys,tempfile,time
from pathlib import Path
from contextlib import ExitStack

def require(value,msg):
    if not value: raise RuntimeError(msg)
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

def main(candidate,verifier):
    require(os.geteuid()==0 and os.environ['CI_FIXTURE_RUNNER']=='github-hosted-arm64','host lease')
    # -I ignores ambient import path; read only hash-pinned sibling validation code.
    seal=Path(__file__).with_name('sealed_runner.py').read_bytes()
    require(hashlib.sha256(seal).hexdigest()=='30133542a5fd7db9207b831b294f1762d4a9479a1b487621b3ab998863733b3d','network verifier changed')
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
        base=snap();require(re.fullmatch('[0-9a-f]{64}',base),'snapshot missing')
        bridge='brci'+job[:10];verify_net();expected_bridge=bridge
        netid=d('network','create','--driver','bridge','--opt','com.docker.network.bridge.name='+bridge,'--opt','com.docker.network.bridge.gateway_mode_ipv4=nat','--label',owned,network);require(re.fullmatch('[0-9a-f]{64}',netid),'network id')
        def net_check():
            verify_net(bridge)
            require(label('network',netid)==job and d('network','inspect','--format','{{.Id}} {{.Internal}} {{.Driver}} {{index .Options "com.docker.network.bridge.name"}} {{.EnableIPv6}}',netid)==f'{netid} false bridge {bridge} false','network drift')
        def clean_net():net_check();d('network','rm',netid)
        ex.callback(clean_net);net_check()
        cfg=tmp/'controls';cfg.mkdir(mode=0o755)
        fold=cfg/'managed-reader';fold.mkdir(mode=0o755);
        floor=fold/'reader-floor.json';floor.write_bytes(h['encoded'](dict(schema_version='cutline.reader-authority.v1',authority_id=job,generation=1,required_contracts=['cutline.execution.v1'])))
        release=cfg/'release';owner=cfg/'owner';outer=cfg/'outer'
        for p in (release,owner,outer):p.touch(mode=0o644)
        out=ex.enter_context(outer.open('rb'));fcntl.flock(out,fcntl.LOCK_EX|fcntl.LOCK_NB)
        g=ex.enter_context(release.open('rb'));gate=h['ManagedGate'](g.fileno(),release);gate.acquire()
        import types,select
        sealed=dict(h);registry='fixture-config.invalid/cutline-ci'
        prior_iid=tail['read_receipt'](facts['receipt']);cand_ref=registry+'@'+candidate;prior_ref=registry+'@'+prior_iid
        require(len({candidate,prior_iid,verifier})==3 and d('image','inspect','--format','{{.Id}} {{.Os}}/{{.Architecture}} {{index .Config.Labels "cutline.fixture.source"}}',prior_iid)==prior_iid+' linux/arm64 '+tail['SHA'],'prior source/image mismatch')
        codehash=Path('fixture-source.digest').read_text().strip()
        policy={'schema':'cutline.managed-images.v1','authority_id':job,'minimum_generation':1,'minimum_contracts':['cutline.execution.v1'],
                'images':{ref:{'source_sha256':codehash,'supported_contracts':['cutline.execution.v1']} for ref in (cand_ref,prior_ref)}}
        pp=cfg/'managed-images.json';pp.write_bytes(h['encoded'](policy));pp.chmod(0o444)
        sealed.update(CONFIG=cfg,REGISTRY=registry,DOCKER='private-fixture-docker')
        for namefn in ('managed_policy','image_allowed','stop_verified','managed_switch'):
            fn=h[namefn];sealed[namefn]=types.FunctionType(fn.__code__,sealed,namefn,fn.__defaults__,fn.__closure__);sealed[namefn].__kwdefaults__=fn.__kwdefaults__
        slots={};current=[None];events=[]
        class IntentionalControlLoss(Exception):pass
        def run_role(role,ref,identity):
            candidate={cand_ref:candidate_iid,prior_ref:prior_iid}[ref]
            approved=sealed['managed_policy'](ref)
            sess=cfg/('session-'+role);sess.mkdir(mode=0o755)
            listener=ex.enter_context(socket.socket(socket.AF_UNIX,socket.SOCK_STREAM));ctrl=sess/'control.sock';listener.bind(str(ctrl));ctrl.chmod(0o622);listener.listen(1)
            paths=dict(data=data,owner=owner,release=release,authority=floor,control=ctrl)
            # Source digest is independently computed on the exact patched build tree by the workflow; app re-checks it.
            codehash=Path('fixture-source.digest').read_text().strip();require(re.fullmatch('[0-9a-f]{64}',codehash),'source digest')
            imagepin=sess/'fixture-image-id';imagepin.write_bytes(candidate.encode());imagepin.chmod(0o444)
            pins={k:h['pinned'](p,k) for k,p in paths.items()}
            invocation=secrets.token_hex(16)
            doc=h['encoded'](dict(schema='cutline.managed-launch.v1',invocation_id=invocation,candidate_id='fixture-local-config:'+candidate,source_sha256=codehash,expires_at=int(time.time())+115,authority_id=job,generation=1,authority_sha256=quoted(floor.read_bytes()),contracts=['cutline.execution.v1'],pins=pins))
            ticket=sess/'ticket.json';ticket.write_bytes(doc);ticket.chmod(0o444)
            mounts=[(release,h['GATE_TARGET']),(owner,h['M_OWNER']),(fold,h['M_READER']),(sess,h['M_LAUNCH'])]
            args=[]
            for src,dst in mounts:args+=['--mount',f'type=bind,src={src},dst={dst},readonly,bind-propagation=rprivate']
            flags={**h['M_OFF'],'CUTLINE_REQUIRE_EXISTING_DATA':'1','CUTLINE_LIFECYCLE_MODE':'managed','CUTLINE_MANAGED_LAUNCH':'/run/cutline-managed/ticket.json','CUTLINE_ADMISSION_LOCK':h['GATE_TARGET'],'CUTLINE_OWNER_PASSWORD':'synthetic-fixture-only-not-a-secret'}
            for k,val in flags.items():args+=['--env',k+'='+val]
            cname=name+'-'+role
            cid=None
            def make_candidate():
                nonlocal cid
                cid=d('create','--name',cname,'--label',owned,*safe,'--init=false','--restart=no','--network',network,'--publish','127.0.0.1:8078:8078','--tmpfs','/tmp:rw,nosuid,nodev','--mount',f'type=volume,src={v},dst=/data',*args,candidate)
                require(re.fullmatch('[0-9a-f]{64}',cid),'cid')
            def f(c,fmt):
                require(c==cid,'foreign container');return d('container','inspect','--format',fmt,c)
            def lookup():return d('container','ls','--no-trunc','--all','--filter','name=^/'+cname+'$','--format','{{.ID}}')
            def own():require(lookup()==cid and f(cid,'{{index .Config.Labels "cutline.fixture.job"}}')==job and f(cid,'{{.Image}}')==candidate,'container drift')
            removed=False
            def absent():
                require(not lookup() and d('container','ls','--all','--no-trunc','--filter','id='+cid,'--format','{{.ID}}')=='','candidate not fully retired')
            def remove():
                if cid is None:return
                if removed:absent();return
                own();d('rm','-f',cid)
            ex.callback(remove)
            pub=(('127.0.0.1','8078'),)
            def check():
                own();net_check();volume_check()
                require(sealed['managed_policy'](ref)==approved and os.path.samestat(os.fstat(out.fileno()),outer.lstat()),'policy or outer lock changed')
                require(all(h['pinned'](p,k)==pins[k] for k,p in paths.items()) and ticket.read_bytes()==doc and imagepin.read_bytes()==candidate.encode(),'protected inputs changed')
            def pid():
                net_check();own();require(f(cid,'{{.State.Running}}')=='true','candidate not running')
                observed=f(cid,'{{json .NetworkSettings.Ports}}')
                result=runtime_port_shape(observed)
                if result!='exact-loopback': print('Runtime port projection:',result,flush=True)
                require(h['_validated_managed_ports'](observed)==pub,'endpoint drift')
                require(json.loads(f(cid,'{{json .NetworkSettings.Networks}}'))[network]['NetworkID']==netid and len(json.loads(f(cid,'{{json .NetworkSettings.Networks}}')))==1,'network binding')
                x=int(f(cid,'{{.State.Pid}}'));require(x>0,'no PID');return x
            def health():
                before=pid()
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
                require(pid()==before,'wrong responder')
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
            def mark_removed():
                nonlocal removed
                removed=True;absent()
            make_candidate();own()
            require(h['_validate_prestart'](cid,candidate,candidate,mounts,data,security_json=security,lookup=lookup,inspect_field=f)==pub,'publication drift')
            scope={'ref':ref,'cid':cid,'own':own,'lookup':lookup,'inspect':f,'removed':mark_removed,'absent':absent,
                   'pid':pid,'health':health,'image':candidate}
            slots[role]=scope;current[0]=scope;identity['cid']=cid
            before_start();d('start',cid)
            def choose_health():
                health()
                if role!='failed':return
                pid0=pid();pfd=os.pidfd_open(pid0);ex.callback(os.close,pfd)
                require(pid()==pid0,'candidate changed');scope['pfd']=pfd;events.append('real-loss-before-commit')
                raise IntentionalControlLoss()
            try:
                h['paired_session'](listener,uid=10001,peer_pid=pid,gate=gate,check=check,health=choose_health,invocation=invocation,digest=quoted(doc),deadline=time.monotonic()+92)
            except IntentionalControlLoss:
                watch=select.poll();watch.register(scope['pfd'],select.POLLIN)
                require(role=='failed' and any(ev&select.POLLIN for _,ev in watch.poll(15000)),'candidate failed to drain autonomously')
                own();require(f(cid,'{{.State.Status}} {{.State.Pid}} {{.State.ExitCode}} {{.State.OOMKilled}} {{.RestartCount}}')=='exited 0 0 false 0','candidate did not exit cleanly')
                events.append('drained');raise
            require(role in ('warm','restored'),'unexpected failed-candidate COMMIT')
            events.append(role+'-committed');scope['health']()
        candidate_iid=candidate
        def scoped_lookup():
            return current[0]['lookup']() if current[0] is not None else ''
        def scoped_inspect(cid,fmt):
            active=current[0];require(active and cid==active['cid'] and fmt=='{{.State.Running}}/{{.State.Pid}}/{{.State.Restarting}}','unapproved stop projection')
            active['own']();return active['inspect'](cid,fmt)
        def scoped_invoke(token,*args,**kw):
            active=current[0];require(token=='private-fixture-docker' and active and
                 args in [('update','--restart=no',active['cid']),('stop','--time','20',active['cid']),('rm',active['cid'])],'unexpected retirement command')
            active['own']();d(*args)
            if args[0]=='stop':
                require(active['inspect'](active['cid'],'{{.State.Status}} {{.State.Pid}} {{.State.ExitCode}} {{.State.OOMKilled}} {{.RestartCount}}')=='exited 0 0 false 0','unclean managed stop')
            if args[0]=='rm':
                active['removed']();current[0]=None
        def override(path,ref,denied):
            require(path==cfg/'current.image.json' and ref in (cand_ref,prior_ref) and denied==cfg/'managed-sessions'/'not-authorized'
                    and not os.path.lexists(denied),'unexpected fixture override')
            path.write_bytes(h['encoded']({'fixture':True,'restart':'no','authorized':False}));path.chmod(0o444)
        def read_idle(data_path,*,require_contract):
            require(data==data_path and require_contract and gate.held,'idle check outside gate')
            stopped_volume()
            try:
                result=helper_run('python','/app/protected_snapshot.py','/data',ro=True,inp=json.dumps(dict(key=key,marker=marker,check_idle=True,expected=base)))
                require(result==base,'stopped-idle proof or ledger mismatched')
            finally:stopped_volume()
        def next_attempt(ref,data_path,g,outerfd,ident):
            require(data_path==data and g is gate and outerfd==out.fileno(),'unbound attempt')
            if ref==cand_ref:
                require(events==['warm-committed','warm-retired'],'candidate out of order')
                run_role('failed',ref,ident);raise RuntimeError('failed candidate unexpectedly committed')
            require(ref==prior_ref and events==['warm-committed','warm-retired','real-loss-before-commit','drained'] and gate.held,'unapproved fallback')
            slots['failed']['absent']();require(snap()==base,'snapshot changed after crash before fallback')
            with owner.open('rb') as ownerprobe:
                fcntl.flock(ownerprobe,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with socket.socket() as free:
                    free.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);free.bind(('127.0.0.1',8078));free.listen(1)
            run_role('restored',ref,ident)
        sealed.update(managed_attempt=next_attempt,managed_override=override,cid_named=scoped_lookup,inspect=scoped_inspect,invoke=scoped_invoke,assert_idle=read_idle)
        read_idle(data,require_contract=True);run_role('warm',prior_ref,{})
        warm=slots['warm'];sealed['stop_verified'](retire=True,expected=warm['cid'])
        warm['absent']();require(snap()==base,'prequalification changed snapshot')
        events.append('warm-retired');gate.acquire()
        try:sealed['managed_switch'](cand_ref,prior_ref,data,gate,out.fileno())
        except RuntimeError as error:
            require(str(error)=='Candidate failed; a separately qualified paid-off predecessor was restored.','switch did not report verified fallback')
        else:raise RuntimeError('unexpected normal switch completion')
        require(events==['warm-committed','warm-retired','real-loss-before-commit','drained','restored-committed'],'incomplete fallback chronology')
        restored=slots['restored'];require(restored['cid']!=warm['cid'] and restored['cid']!=slots['failed']['cid'] and restored['image']==prior_iid,'wrong fallback')
        restored['health']();slots['failed']['absent']()
        sealed['stop_verified'](retire=True,expected=restored['cid']);restored['absent']();gate.acquire()
        require(snap()==base,'restored predecessor changed protected ledger')
        print('PASS: real managed switch restored prequalified fixture prior automatically after pre-COMMIT control loss. Original PID exited/CID retired; distinct fallback CID healthy; original synthetic receipt, pin and exposure unchanged. Not automatic post-deploy restart or production authorization.',flush=True)
if __name__=='__main__':main(*sys.argv[1:])

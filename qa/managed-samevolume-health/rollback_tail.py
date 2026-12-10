"""CI-fixture-only predecessor tail, called inside positive controller ExitStack.
No Docker socket selected here; d/net_check/volume_check/snap/own supplied by its
pinned hosted workflow. Caller holds job's exclusive lease and volume fd throughout.
"""
import hashlib,http.client,json,os,re,socket,subprocess,tempfile,time,stat
from pathlib import Path
SHA='545cf3ef5ecbc4e60404a00ec8f0425f62610458'
def ok(x): 
    if not x: raise RuntimeError('isolated predecessor gate failed')
def image(x): return isinstance(x,str) and re.fullmatch(r'sha256:[0-9a-f]{64}',x)
def cid(x): return isinstance(x,str) and re.fullmatch(r'[0-9a-f]{64}',x)
ARCHIVE = '386354446ebf66806910931d5e0bc8c7fed917644d3509ee070a5e158fe4fe8f'
TREE = '1704350d2d9262c89a1583d8071cbb4ca34fff93'
def build_predecessor(repo,build_exact_archive,receipt,verify_outer):
    """Use only exact Git archive, never build working tree, tags, overlays or labels as authority."""
    ok(os.geteuid()==0 and os.environ.get('CI_FIXTURE_RUNNER')=='github-hosted-arm64')
    ok(verify_outer() is True)  # pinned hosted outer only, not private runtime
    def git(*args):
        return subprocess.check_output(['/usr/bin/git','--no-replace-objects','-C',str(repo),*args],timeout=60)
    ok(git('rev-parse',SHA+'^{tree}').decode().strip()==TREE)
    tar=git('archive','--format=tar',SHA)
    ok(hashlib.sha256(tar).hexdigest()==ARCHIVE)
    with tempfile.TemporaryDirectory(prefix='cutline-predecessor-',dir='/run') as tmp:
        iid=Path(tmp)/'iid'
        # Outer hosted build is separate from private inner runtime; no inner build.
        # No free-form context path/tag/image-ID is accepted; iidfile is new and private.
        ok(verify_outer() is True)
        build_exact_archive(('build','--platform','linux/arm64','--label','cutline.fixture.source='+SHA,'--iidfile',str(iid),'-'),tar)
        result=iid.read_text().strip()
        ok(image(result))
        # receipt lives in host-owned, private, never-app-mounted orchestration directory.
        receipt=Path(receipt); secure_parent(receipt)
        with receipt.open('x') as f:
            os.fchmod(f.fileno(),0o400)
            json.dump(dict(source=SHA,tree=TREE,archive=ARCHIVE,iid=result),f)
            f.flush();os.fsync(f.fileno())
        return result

def secure_parent(path):
    ok(path.is_absolute() and path.parent.resolve()==path.parent and
       path.parent.parent==Path('/var/tmp') and re.fullmatch(r'cutline-net-ci-[A-Za-z0-9_-]+',path.parent.name) and
       path.parent.stat().st_uid==0 and stat.S_IMODE(path.parent.stat().st_mode)==0o700)
def read_receipt(path):
    path=Path(path);secure_parent(path)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd) as f:
        st=os.fstat(f.fileno())
        ok(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1 and
           stat.S_IMODE(st.st_mode)==0o400 and 0<st.st_size<1024)
        doc=json.load(f,object_pairs_hook=unique_pairs)
    ok(set(doc)=={'source','tree','archive','iid'} and doc['source']==SHA and doc['tree']==TREE and doc['archive']==ARCHIVE and image(doc['iid']))
    return doc['iid']
def probe(route,timeout):
    # Direct literal loopback, no proxy/redirect, credentials or returned body.
    conn=http.client.HTTPConnection('127.0.0.1',8078,timeout=timeout)
    try:
        conn.request('GET',route);return conn.getresponse().status
    finally: conn.close()

def verify_predecessor_identity(identity):
    initial=identity()
    deadline=time.monotonic()+25
    for route,expected in (('/healthz',200),('/sign-in',200),('/api/runs',401)):
        while True:
            ok(identity()==initial)
            remaining=deadline-time.monotonic()
            ok(remaining>0)
            try: status=probe(route,min(2,remaining))
            except (OSError,http.client.RemoteDisconnected):
                ok(identity()==initial)
                time.sleep(.15);continue
            ok(identity()==initial and status==expected);break

# Docker evaluates these fixed projections. No raw Config, Env, labels, State or
# free-form command-line arguments are ever retrieved (even for unknown inputs).
ENV={'CUTLINE_OWNER_PASSWORD':'synthetic-fixture-only-not-a-secret','CUTLINE_REQUIRE_EXISTING_DATA':'1','CUTLINE_ENABLE_LIVE':'0','CUTLINE_PUBLIC_LIVE':'0','CUTLINE_PUBLIC_SIGNUP':'0','CUTLINE_V3_OFFLINE':'1'}
ENV_MASK='{{range $e := .Config.Env}}{{$k := index (split $e "=") 0}}{{if and (ge (len $k) 8) (eq (slice $k 0 8) "CUTLINE_")}}'+''.join(('{{if ' if i==0 else '{{else if ')+'eq $e '+json.dumps(k+'='+v)+'}}'+str(i) for i,(k,v) in enumerate(ENV.items()))+'{{else}}X{{end}}{{end}}{{end}}'
def field(path): return '{{json .'+path+'}}'
COMMON={k:field(k) for k in ('Id','Image','State.Status','State.Running','State.Pid','State.ExitCode','State.OOMKilled','State.StartedAt','RestartCount','HostConfig.RestartPolicy.Name')}
COMMON['Config.Labels.cutline.fixture.job']='{{json (index .Config.Labels "cutline.fixture.job")}}'
DETAIL={k:field(k) for k in ('Config.Image','Config.User','HostConfig.NetworkMode','HostConfig.Privileged','HostConfig.ReadonlyRootfs','HostConfig.CapDrop','HostConfig.SecurityOpt','HostConfig.PidMode','HostConfig.PortBindings','NetworkSettings.Ports')}
DETAIL.update({'Config.CmdOK':'{{eq (json .Config.Cmd) '+json.dumps('["python","-m","cutline.server","--host","0.0.0.0","--data","/data"]')+'}}',
 'Config.EnvMask':'"'+ENV_MASK+'"','Config.EntryEmpty':'{{not .Config.Entrypoint}}',
 'HostConfig.CapAddEmpty':'{{not .HostConfig.CapAdd}}','HostConfig.DevicesEmpty':'{{not .HostConfig.Devices}}',
 'NetworkSettings.Networks':'[{{range $name,$v := .NetworkSettings.Networks}}[{{json $name}},{{json $v.NetworkID}}],{{end}}null]',
 'Mounts':'[{{range .Mounts}}{'+','.join(json.dumps(k)+':'+field(k) for k in ('Type','Name','Driver','Source','Destination','RW','Propagation'))+'},{{end}}null]'})
IMG={k:field(k) for k in ('Id','Os','Architecture','Config.User')}
IMG['Config.Labels.cutline.fixture.source']='{{json (index .Config.Labels "cutline.fixture.source")}}'
MAP={'candidate':('container',COMMON),'predecessor':('container',{**COMMON,**DETAIL}),'image':('image',IMG)}
FORMATS={role:'{'+','.join(json.dumps(k)+':'+v for k,v in fields.items())+'}' for role,(_,fields) in MAP.items()}
def unique_pairs(pairs):
    result={}
    for key,value in pairs:
        ok(key not in result);result[key]=value
    return result

def networks(records):
    ok(type(records) is list and records and records[-1] is None)
    parsed={}
    for row in records[:-1]:
        ok(type(row) is list and len(row)==2 and all(type(x) is str for x in row) and row[0] not in parsed)
        parsed[row[0]]={'NetworkID':row[1]}
    return parsed

def projected(d,role,oid):
    ok(role in MAP and (image(oid) if role=='image' else cid(oid)))
    kind,fields=MAP[role]
    doc=json.loads(d(kind,'inspect','--format',FORMATS[role],oid),object_pairs_hook=unique_pairs)
    ok(type(doc) is dict and set(doc)==set(fields))
    res={}
    for k,val in doc.items():
        parts=k.split('.') if '.Labels.' not in k else ['Config','Labels',k.split('.Labels.')[1]]
        dest=res
        for part in parts[:-1]:dest=dest.setdefault(part,{})
        dest[parts[-1]]=val
    if role=='predecessor':
        ok(type(res['Mounts']) is list and res['Mounts'] and res['Mounts'].pop() is None)
        res['NetworkSettings']['Networks']=networks(res['NetworkSettings']['Networks'])
    return res

def cfg(p,iid,job,v,data,network,netid,running=False):
    ok(p['Image']==iid and p['Config']['Image']==iid and p['Config']['User']=='10001:10001'
       and p['Config']['Labels']['cutline.fixture.job']==job and p['Config']['EntryEmpty'] is True and p['Config']['CmdOK'] is True and sorted(p['Config']['EnvMask'])==list('012345'))
    h=p['HostConfig'];ok(h['NetworkMode']==network and not h['Privileged'] and h['CapAddEmpty'] is True
        and h['ReadonlyRootfs'] and h['CapDrop']==['ALL'] and 'no-new-privileges' in [s.split(':')[0] for s in h['SecurityOpt']]
        and h['RestartPolicy']['Name']=='no' and not h['PidMode'] and h['DevicesEmpty'] is True
        and h['PortBindings']=={'8078/tcp':[{'HostIp':'127.0.0.1','HostPort':'8078'}]})
    mounts=[m for m in p['Mounts'] if m['Type']!='tmpfs']
    ok(len(mounts)==1 and mounts[0]['Type']=='volume' and mounts[0]['Name']==v and mounts[0]['Driver']=='local' and mounts[0]['Source']==str(data) and mounts[0]['Destination']=='/data' and mounts[0]['RW'] is True and mounts[0]['Propagation'] in ('','rprivate'))
    ns=p['NetworkSettings']['Networks'];ok(set(ns)=={network} and ns[network].get('NetworkID') in ((netid,) if running else ('',netid)))
    if running:
        ok(p['State']['Running'] and p['State']['Pid']>1 and p['NetworkSettings']['Ports']==h['PortBindings'])
def inner_guard(*,host_namespaces,private_namespaces,socket_identity,daemon_pid,daemon_starttime,private_bridge_check):
    """Supply root runner's out-of-band pins after private dockerd creation, before handoff.
    No docker command/SSH/environment fallback. Namespace/socket/process metadata only.
    """
    def ns(pid,n): return os.stat(f'/proc/{pid}/ns/{n}').st_ino
    def check():
        try:
            names=('mnt','net','pid')
            if any(private_namespaces[n]==host_namespaces[n] or
                   ns('self',n)!=private_namespaces[n] or ns(1,n)!=private_namespaces[n] or
                   ns(daemon_pid,n)!=private_namespaces[n] for n in names):return False
            cmd=Path(f'/proc/{daemon_pid}/comm').read_text().strip()
            start=Path(f'/proc/{daemon_pid}/stat').read_text().rsplit(')',1)[1].split()[19]
            st=os.lstat('/run/docker.sock')
            return bool(os.geteuid()==0 and cmd=='dockerd' and str(daemon_starttime)==start and
                os.path.realpath('/var/run/docker.sock')=='/run/docker.sock' and stat.S_ISSOCK(st.st_mode)
                and st.st_uid==0 and (st.st_dev,st.st_ino)==socket_identity and private_bridge_check() is True)
        except (KeyError,OSError,IndexError,ValueError):return False
    return check

def checked_inner(transport,verify_inner):
    # verify_inner is the independently reviewed orchestrator preflight; it must
    # check pinned namespace IDs + owned socket inode/private daemon before returning True.
    # It must never be constructed from container or application-provided input.
    ok(verify_inner() is True)
    def dispatch(*args,**kwargs):
        ok(verify_inner() is True)
        return transport(*args,**kwargs)
    return dispatch

def require_clean_stop(row):
    state=row['State'];code=state['ExitCode']
    summary={'status':state['Status'] if state['Status'] in ('exited','running','dead','restarting','removing') else 'other',
             'pid_zero':type(state['Pid']) is int and state['Pid']==0,'not_running':state['Running'] is False,
             'not_oom':state['OOMKilled'] is False,'zero_restarts':type(row['RestartCount']) is int and row['RestartCount']==0,
             'exit_category':({0:'zero',130:'sigint-130',137:'sigkill-137',143:'sigterm-143'}.get(code,'other') if type(code) is int else 'invalid')}
    print('PREDECESSOR_STOP '+json.dumps(summary,sort_keys=True),flush=True)
    ok(summary['status']=='exited' and summary['pid_zero'] and summary['not_running'] and summary['not_oom']
       and summary['zero_restarts'] and summary['exit_category']=='zero')

def rollback(*,d,verify_inner,own,candidate_cid,candidate_iid,host_build_receipt,verifier,expected,job,v,data,network,netid,net_check,volume_check,snap):
    d=checked_inner(d,verify_inner)
    previous=read_receipt(host_build_receipt)
    ok(os.geteuid()==0 and os.getenv('CI_FIXTURE_RUNNER')=='github-hosted-arm64' and cid(candidate_cid)
       and re.fullmatch('[a-f0-9]{32}',job) and v=='cutline-ci-'+job+'-data' and network=='cutline-ci-'+job+'-bridge'
       and cid(netid) and image(previous) and len({candidate_iid,previous,verifier})==3 and re.fullmatch('[a-f0-9]{64}',expected))
    def retired():
        ok(verify_inner() is True); own(); x=projected(d,'candidate',candidate_cid)
        ok(x['Id']==candidate_cid and x['Image']==candidate_iid and x['State']['Status']=='exited' and not x['State']['Running'] and x['State']['Pid']==0 and x['State']['ExitCode']==0 and x['RestartCount']==0 and x['HostConfig']['RestartPolicy']['Name']=='no' and x['Config']['Labels']['cutline.fixture.job']==job and not x['State']['OOMKilled'])
    def gate(runners=''):
        retired(); ok(verify_inner() is True);net_check();ok(verify_inner() is True);volume_check()
        ok(d('ps','--no-trunc','--filter','volume='+v,'--format','{{.ID}}')==runners)
    def free():
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',8078));s.listen(1)
    details=projected(d,'image',previous)
    ok(details['Id']==previous and details['Os']=='linux' and details['Architecture']=='arm64' and details['Config']['User']=='10001:10001' and details['Config']['Labels']['cutline.fixture.source']==SHA)
    gate();free();ok(verify_inner() is True and snap()==expected);gate()
    args=sum((['--env',k+'='+v] for k,v in ENV.items()),[])
    c=d('create','--name','cutline-ci-'+job+'-predecessor','--label','cutline.fixture.job='+job,'--user','10001:10001','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--restart=no','--network',network,'--publish','127.0.0.1:8078:8078','--mount','type=volume,src='+v+',dst=/data','--tmpfs','/tmp:rw,nosuid,nodev',*args,previous);ok(cid(c))
    def owned():
        x=projected(d,'predecessor',c);ok(x['Id']==c and x['Config']['Labels']['cutline.fixture.job']==job and x['Image']==previous);return x
    try:
        x=owned();cfg(x,previous,job,v,data,network,netid)
        gate();free();d('start',c)
        def identity():
            gate(c);x=owned();cfg(x,previous,job,v,data,network,netid,True)
            return (x['Id'],x['Image'],x['State']['Pid'],x['State']['StartedAt'])
        verify_predecessor_identity(identity)
        print('CHECKPOINT: pinned predecessor served /healthz 200, /sign-in 200, /api/runs 401; stop and snapshot pending.',flush=True)
        # Exact staging main() catches KeyboardInterrupt; its Dockerfile runs python as PID 1.
        # This selects the legacy application's graceful path, not evidence that SIGTERM is graceful.
        owned();d('stop','--signal','SIGINT','--time','15',c)
        require_clean_stop(owned())
        gate();free();ok(verify_inner() is True and snap()==expected);gate()
        return 'exited-zero'
    finally:
        owned();d('rm','-f',c)

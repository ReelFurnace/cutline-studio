"""Disposable hosted VM only. A second dockerd in new mount/net/PID namespaces. No uplink."""
import shutil,hashlib,json,os,re,socket,stat,subprocess,sys,tempfile,time
from pathlib import Path

def need(ok,why):
    if not ok: raise RuntimeError(why)

def out(*a,timeout=120):
    return subprocess.check_output(a,text=True,timeout=timeout).strip()
def ns(n):return os.readlink('/proc/self/ns/'+n)
def verify_network(bridge=''):
    # rtnetlink reports *this* namespace; inherited sysfs alone would not.
    links=json.loads(out('ip','-d','-j','link','show'))
    allowed={'lo'}
    for row in links:
        k=row.get('linkinfo',{}).get('info_kind')
        if row['ifname']=='lo':continue
        if bridge and row['ifname']==bridge and k=='bridge': allowed.add(bridge);continue
        if bridge and k=='veth' and row.get('master')==bridge:allowed.add(row['ifname']);continue
        raise RuntimeError('unowned interface in fixture namespace')
    for fam in ('-4','-6'):
        routes=json.loads(out('ip','-j',fam,'route','show','table','all'))
        for row in routes:
            need(row.get('dst') not in ('default','0.0.0.0/0','::/0') and
                 row.get('dev') in allowed and not row.get('gateway') and not row.get('nexthops'),
                 'foreign or default route in fixture namespace')
    return allowed

def validate_system_dir(path):
    for item in [*reversed(path.parents),path]:
        st=item.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,'untrusted helper directory')
def owned_helper(name):
    need(name in ('iptables','ip6tables'),'unexpected helper')
    for d in (Path('/usr/sbin'),Path('/etc/alternatives')):validate_system_dir(d)
    original=Path('/usr/sbin')/name
    node=original
    for _ in range(5):
        st=node.lstat()
        need(st.st_uid==0,'untrusted system helper')
        if stat.S_ISREG(st.st_mode):
            need(node.parent==Path('/usr/sbin') and node.name in (name,name+'-nft',name+'-legacy','xtables-nft-multi','xtables-legacy-multi')
                 and not st.st_mode&0o022 and bool(st.st_mode&0o111),'untrusted netfilter binary')
            return original
        need(stat.S_ISLNK(st.st_mode),'unexpected helper type')
        dest=Path(os.readlink(node))
        if not dest.is_absolute():dest=node.parent/dest
        need(dest in (Path('/etc/alternatives')/name,Path('/usr/sbin')/(name+'-nft'),Path('/usr/sbin')/(name+'-legacy'),Path('/usr/sbin/xtables-nft-multi'),Path('/usr/sbin/xtables-legacy-multi')),'unexpected alternatives target')
        node=dest
    raise RuntimeError('alternatives cycle')
def helper_env():
    baseline='/usr/bin:/bin'
    need(os.environ.get('PATH')==baseline,'unexpected daemon environment')
    tiny=Path('/run/fixture-netfilter-bin')
    tiny.mkdir(mode=0o700); validate_system_dir(tiny)
    observed={}
    for name in ('iptables','ip6tables'):
        visible=shutil.which(name,path=baseline)
        try:original=owned_helper(name)
        except FileNotFoundError:
            need(visible is None,'unverified fallback netfilter helper')
            observed[name]={'lookup_before':bool(visible),'installed_trusted':False,'alias_added':False}
            continue
        if visible is None:(tiny/name).symlink_to(original)
        else:need(os.path.samefile(visible,original),'unexpected existing netfilter helper')
        observed[name]={'lookup_before':bool(visible),'installed_trusted':True,'alias_added':visible is None}
    print('PRIVATE_HELPER_DISCOVERY '+json.dumps(observed,sort_keys=True),flush=True)
    # Expose only distro-selected netfilter frontends, not sbin/modprobe, policies, or alternate backends.
    added=any(row['alias_added'] for row in observed.values())
    return {**os.environ,'PATH':baseline+(':'+str(tiny) if added else '')}
def visible_id(fdinfo):
    rows=[row for row in fdinfo.splitlines() if row.startswith('mnt_id:')]
    need(len(rows)==1 and re.fullmatch(r'mnt_id:\s*[1-9][0-9]*',rows[0]),'ambiguous fd mount id')
    return int(rows[0].split(':')[1])
def verified_run_mount(old_id,new_id,lines,source):
    need(old_id!=new_id and re.fullmatch(r'cutline-ci-run-[0-9a-f]{24}',source),'invalid private mount identity')
    selected=[r.split() for r in lines.splitlines() if r.split(' ',1)[0]==str(new_id)]
    need(len(selected)==1,'visible mount ID absent or duplicated')
    fields=selected[0]
    need(fields.count('-')==1 and fields.index('-')>=6,'malformed mount table record')
    sep=fields.index('-')
    need(len(fields)==sep+4 and fields[3:5]==['/','/run'] and
         set(('rw','nosuid','nodev'))<=set(fields[5].split(',')) and
         fields[sep+1:sep+3]==['tmpfs',source],'wrong visible /run mount')
def run_fd_id(fd):
    return visible_id(Path(f'/proc/self/fdinfo/{fd}').read_text())
def resolver_target(mode, raw, resolved):
    """Ubuntu known direct paths only. Never follow arbitrary links into the host."""
    permitted=('/run/systemd/resolve/stub-resolv.conf','/run/systemd/resolve/resolv.conf')
    if stat.S_ISREG(mode) and raw is None and resolved=='/etc/resolv.conf':return resolved
    if stat.S_ISLNK(mode) and resolved in permitted and raw in (resolved,'..'+resolved):return resolved
    raise RuntimeError('unknown resolver layout')

def audited_tail():
    raw=Path(__file__).with_name('rollback_tail.py').read_bytes()
    need(hashlib.sha256(raw).hexdigest()=='68088c130806786d4af8d21d9e31047ad34a8baf09ce027f4873a2abb796a163','tail bytes')
    g={'__name__':'_ci_tail'};exec(compile(raw,'ci_tail','exec'),g);return g

def nsnum(v):
    m=re.fullmatch(r'(?:net|mnt|pid):\[([1-9][0-9]*)\]',v)
    need(m,'invalid namespace token');return int(m.group(1))
def read_facts():
    fd=os.open('/run/cutline-fixture-facts.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    with os.fdopen(fd) as f:
        st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1 and
                              stat.S_IMODE(st.st_mode)==0o400 and 0<st.st_size<1024,'unsafe facts')
        return json.load(f)
def run(iid,vid):
    need(os.geteuid()==0 and os.environ.get('CI_FIXTURE_RUNNER')=='github-hosted-arm64','supported runner only')
    need(all(re.fullmatch('sha256:[0-9a-f]{64}',x) for x in (iid,vid)) and iid!=vid,'bad IDs')
    ids=[ns(n) for n in ('net','mnt','pid')]
    with tempfile.TemporaryDirectory(dir='/var/tmp',prefix='cutline-net-ci-') as work:
        p=Path(work);need(p.stat().st_uid==0 and stat.S_IMODE(p.stat().st_mode)==0o700,'private job root')
        # Predecessor bare repository is created fresh below private root, rather than trusting a non-root Git config/hooks.
        bare=p/'verified.git';out('/usr/bin/git','init','--bare',str(bare))
        pack=Path('../frozen-predecessor.pack')
        fd=os.open(pack,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
        with os.fdopen(fd,'rb') as stream:
            st=os.fstat(stream.fileno());need(stat.S_ISREG(st.st_mode) and 0<st.st_size<64*1024*1024,'unexpected fixture pack')
            subprocess.run(['/usr/bin/git','--git-dir='+str(bare),'index-pack','--stdin'],stdin=stream,check=True,timeout=60,stdout=subprocess.DEVNULL)
        tail=audited_tail()
        sock=Path('/var/run/docker.sock');initial=sock.stat()
        def outer():
            return (os.geteuid()==0 and os.environ.get('CI_FIXTURE_RUNNER')=='github-hosted-arm64' and
                    stat.S_ISSOCK(initial.st_mode) and initial.st_uid==0 and
                    os.path.samestat(initial,sock.stat()) and [ns(n) for n in ('net','mnt','pid')]==ids)
        def build(args,buf):
            need(outer() and tuple(args[:5])==('build','--platform','linux/arm64','--label','cutline.fixture.source='+tail['SHA']) and
                 args[5]=='--iidfile' and Path(args[6]).parent.parent==Path('/run') and
                 Path(args[6]).parent.name.startswith('cutline-predecessor-') and Path(args[6]).name=='iid' and args[7:]==('-',) and
                 hashlib.sha256(buf).hexdigest()==tail['ARCHIVE'],'predecessor build transport')
            # Build from reviewed, independently checked archive, same one-predicate CI overlay as candidate.
            # Copy only regular Docker inputs, never extract arbitrary paths or repository links.
            import tarfile,io
            overlay=Path(__file__).with_name('fixture_overlay.py').read_bytes()
            need(hashlib.sha256(overlay).hexdigest()=='eafb4bb8b905ec15978ac408204d3c1281fc69fe98e72f22ec5dbe616cafaa9e','fixture overlay')
            funcs={'__name__':'_ci_overlay'};exec(compile(overlay,'fixture_overlay','exec'),funcs)
            with tempfile.TemporaryDirectory(dir=p) as ctx:
                ctx=Path(ctx);seen=set()
                with tarfile.open(fileobj=io.BytesIO(buf),mode='r:') as ar:
                    for member in ar:
                        key=member.name
                        if key not in ('Dockerfile','.dockerignore','requirements.txt') and not key.startswith(('cutline/','web/')):continue
                        if member.isdir():continue
                        dest=ctx/key
                        need(member.isfile() and key not in seen and not Path(key).is_absolute() and '..' not in Path(key).parts and dest.parent.resolve().is_relative_to(ctx),'unsafe predecessor archive')
                        seen.add(key);dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(ar.extractfile(member).read())
                funcs['rewrite'](ctx/'cutline/managed_lifecycle.py')
                source=hashlib.sha256();pkg=ctx/'cutline'
                for target in sorted(pkg.rglob('*.py')):
                    raw=target.read_bytes();source.update(target.relative_to(pkg).as_posix().encode()+b'\0'+len(raw).to_bytes(8,'big')+raw)
                need(source.hexdigest()==Path('fixture-source.digest').read_text().strip(),'distinct reviewed revisions have different fixture source')
                subprocess.run(['/usr/bin/docker','--host','unix:///var/run/docker.sock',*args[:-1],str(ctx)],check=True,timeout=240)
        prior=tail['build_predecessor'](bare,build,p/'predecessor.json',outer)
        need(outer() and len({iid,vid,prior})==3,'outer image collision')
        # Outer VM daemon builds/imports nothing into the rehearsal except this explicit three-image export.
        out('/usr/bin/docker','--host','unix:///var/run/docker.sock','image','save','--output',str(p/'images.tar'),iid,vid,prior,timeout=240)
        for name in ('data','containerd-data'): (p/name).mkdir(mode=0o700)
        (p/'resolver').write_text('nameserver 127.0.0.1\noptions timeout:1 attempts:1\n')
        subprocess.run(['unshare','--net','--mount','--propagation','private','--pid','--fork','--kill-child=KILL','--mount-proc','--',sys.executable,'-I',__file__,'inner',work,*ids,iid,vid],check=True,timeout=720)

def inner(work,oldnet,oldmnt,oldpid,iid,vid):
    need(os.getpid()==1 and all(ns(n)!=i for n,i in zip(('net','mnt','pid'),(oldnet,oldmnt,oldpid))),'namespace isolation missing')
    need(os.geteuid()==0 and os.environ.get('CI_FIXTURE_RUNNER')=='github-hosted-arm64','hosted job required')
    p=Path(work)
    need(p.parent==Path('/var/tmp') and p.name.startswith('cutline-net-ci-') and p.resolve()==p and p.stat().st_uid==0 and stat.S_IMODE(p.stat().st_mode)==0o700,'foreign job directory')
    verify_network();out('ip','link','set','lo','up');verify_network()
    resolver=Path('/etc/resolv.conf')
    rmode=resolver.lstat().st_mode
    target=Path(resolver_target(rmode, os.readlink(resolver) if stat.S_ISLNK(rmode) else None,
                               str(resolver.resolve(strict=True))))
    # Capture root-controlled regular target metadata only; never read resolver content.
    need(target.is_file() and not target.is_symlink(),'unexpected resolver target type')
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
    source='cutline-ci-run-'+os.urandom(12).hex()
    original=os.open('/run',flags)
    try:
        old_id=run_fd_id(original)
        out('mount','-t','tmpfs','-o','mode=755,nodev,nosuid',source,'/run')
        private=os.open('/run',flags)
        try: verified_run_mount(old_id,run_fd_id(private),Path('/proc/self/mountinfo').read_text(),source)
        finally: os.close(private)
    finally: os.close(original)
    for name,dest in [('data','/var/lib/docker'),('containerd-data','/var/lib/containerd')]:
        need(Path(dest).is_dir() and Path(dest).resolve()==Path(dest),'unexpected daemon data root')
        out('mount','--bind',str(p/name),dest)
        need(os.path.samestat((p/name).stat(),Path(dest).stat()),'missing private daemon backing')
    # Reopen after binding data roots and verify the actually visible mount immediately before resolver setup.
    private=os.open('/run',flags)
    try: verified_run_mount(old_id,run_fd_id(private),Path('/proc/self/mountinfo').read_text(),source)
    finally: os.close(private)
    if target!=resolver:
        # Target was masked. Create ONLY on the new, empty, private /run tmpfs.
        need(not os.path.lexists('/run/systemd'),'unexpected service in private /run')
        target.parent.mkdir(parents=True,mode=0o755)
        target.touch(mode=0o600,exist_ok=False)
    out('mount','--bind',str(p/'resolver'),str(target))
    need(os.path.samestat((p/'resolver').stat(),resolver.stat()) and
         resolver.read_bytes()==b'nameserver 127.0.0.1\noptions timeout:1 attempts:1\n','isolated resolver binding mismatch')
    need(not Path('/run/docker.sock').exists() and not Path('/run/containerd/containerd.sock').exists(),'foreign runtime')
    conf=Path('/run/fixture-daemon.json');conf.write_text('{}')
    ctl='/run/docker.sock'
    # The absence of --containerd makes dockerd spawn its own managed containerd.
    daemon_env=helper_env()
    daemon=subprocess.Popen(['dockerd','--config-file',str(conf),'--host','unix://'+ctl,'--pidfile','/run/fixture-dockerd.pid','--data-root','/var/lib/docker','--exec-root','/run/ci-exec','--bridge=none','--exec-opt','native.cgroupdriver=cgroupfs','--cgroup-parent','/cutline-ci-'+p.name.split('-')[-1]],env=daemon_env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        socket_ready=False
        for _ in range(80):
            if daemon.poll() is not None:raise RuntimeError('private daemon failed to start')
            if Path(ctl).exists():
                try:
                    root=out('/usr/bin/docker','--host','unix://'+ctl,'info','--format','{{.DockerRootDir}}',timeout=3)
                    if root=='/var/lib/docker':socket_ready=True;break
                except (subprocess.SubprocessError,OSError): pass
            time.sleep(.25)
        need(socket_ready and Path('/run/fixture-dockerd.pid').read_text().strip()==str(daemon.pid),'private daemon unavailable')
        need(os.readlink('/proc/%d/ns/net'%daemon.pid)==ns('net'),'daemon outside fixture namespace')
        verify_network()
        cli=['/usr/bin/docker','--host','unix://'+ctl]
        out(*cli,'image','load','--input',str(p/'images.tar'),timeout=240)
        tail=audited_tail(); prior=tail['read_receipt'](p/'predecessor.json')
        need(len({iid,vid,prior})==3,'bad imported subjects')
        for image in (iid,vid,prior):need(out(*cli,'image','inspect','--format','{{.Id}}',image)==image,'image load mismatch')
        verify_network()
        pins={'outer':dict(net=nsnum(oldnet),mnt=nsnum(oldmnt),pid=nsnum(oldpid)),
              'private':{name:nsnum(ns(name)) for name in ('net','mnt','pid')},
              'daemon':daemon.pid,'start':Path(f'/proc/{daemon.pid}/stat').read_text().rsplit(')',1)[1].split()[19],
              'socket':[Path(ctl).stat().st_dev,Path(ctl).stat().st_ino],
              'receipt':str(p/'predecessor.json')}
        fd=os.open('/run/cutline-fixture-facts.json',os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_WRONLY,0o400)
        with os.fdopen(fd,'w') as f:json.dump(pins,f);f.flush();os.fsync(f.fileno())
        result=subprocess.run([sys.executable,'-I',str(Path(__file__).with_name('controller.py')),iid,vid],timeout=240)
        need(result.returncode==0,'fixture rehearsal refused')
        verify_network()
    finally:
        if daemon.poll() is None:
            daemon.terminate()
            try:daemon.wait(15)
            except subprocess.TimeoutExpired:daemon.kill();daemon.wait(10)
        # Exiting PID namespace kills remaining private descendants even after a failed cleanup.
if __name__=='__main__':
    if len(sys.argv)==3:run(*sys.argv[1:])
    elif len(sys.argv)==8 and sys.argv[1]=='inner':inner(*sys.argv[2:])
    else:raise SystemExit('unexpected invocation')

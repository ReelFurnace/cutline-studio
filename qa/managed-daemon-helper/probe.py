"""Disposable hosted VM only. A second dockerd in new mount/net/PID namespaces. No uplink."""
import shutil,threading,json,os,re,socket,stat,subprocess,sys,tempfile,time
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
LOG_CAP=65536
def append_tail(tail,chunk,cap=LOG_CAP):
    # reader limits each chunk; retain last cap bytes even for a single oversized input.
    return (tail+chunk[-cap:])[-cap:]
def categories(raw):
    # Only matching fixed categories reach stdout. Distinguish incidental warnings from final failed-start evidence.
    lines=raw.lower().splitlines()
    final=[line for line in lines if b'failed to start daemon' in line or b'level=fatal' in line or b'fatal error' in line]
    def of(part):
        return [name for name,terms in (
          ('iptables-binary-missing',(b'iptables not found',b'iptables binary not found',b'failed to find iptables',b'iptables executable file not found')),
          ('executable-lookup',(b'executable file not found',b'no such executable')),
          ('netfilter-permission',(b'could not fetch rule set generation id: permission denied',b'permission denied (you must be root)')),
          ('missing-netfilter-table',(b'table does not exist',b"can't initialize iptables table",b'table is incompatible')),
          ('unsupported-rule-extension',(b'extension addrtype',b'protocol not supported',b'unknown option "--dst-type"')),
          ('nat-chain-creation',(b'failed to create nat chain',b'failed to add jump rules',b'failed to append jump rules')),
          ('kernel-module',(b'missing kernel module',b'module not found')),
          ('container-runtime',(b'containerd',b'context deadline exceeded waiting for')),
          ('network-firewall',(b'iptables',b'nftables',b'nat chain',b'ip6tables',b'firewalld')),
          ('network-controller',(b'network controller',b'bridge driver',b'libnetwork')),
          ('storage-driver',(b'graphdriver',b'graph driver',b'overlay2',b'snapshotter',b'backing filesystem')),
          ('mount-propagation',(b'mount propagation',b'make shared',b'make rshared',b'not a shared mount')),
          ('cgroup',(b'cgroup',b'cgroupfs')),('permission',(b'permission denied',b'operation not permitted')),
          ('space',(b'no space left',)),('daemon-config',(b'unknown flag',b'invalid configuration',b'daemon configuration file')),
          ('unix-socket',(b'unix socket',b'already in use',b'pid file',b'pidfile')),
          ('name-resolution',(b'resolv.conf',b'no such host')),('missing-path',(b'no such file or directory',))
        ) if any(term in part for term in terms)]
    return {'final_error_categories':of(final[-1]) if final else [],
            'other_observed_categories':of(b'\n'.join(lines)),
            'terminal_error_marker':bool(final)}
def drain(stream,tail,lock):
    while True:
        chunk=os.read(stream.fileno(),4096)
        if not chunk:break
        with lock:tail[0]=append_tail(tail[0],chunk)
def run():
    need(os.geteuid()==0 and os.environ.get('CI_FIXTURE_RUNNER')=='github-hosted-arm64','supported runner only')
    ids=[ns(n) for n in ('net','mnt','pid')]
    with tempfile.TemporaryDirectory(dir='/var/tmp',prefix='cutline-net-ci-') as work:
        p=Path(work);need(p.stat().st_uid==0 and stat.S_IMODE(p.stat().st_mode)==0o700,'private job root')
        for name in ('data','containerd-data'): (p/name).mkdir(mode=0o700)
        (p/'resolver').write_text('nameserver 127.0.0.1\noptions timeout:1 attempts:1\n')
        subprocess.run(['unshare','--net','--mount','--propagation','private','--pid','--fork','--kill-child=KILL','--mount-proc','--',sys.executable,'-I',__file__,'inner',work,*ids],check=True,timeout=100)

def inner(work,oldnet,oldmnt,oldpid):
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
    logpath=Path('/run/fixture-diagnostic-tail')
    with os.fdopen(os.open(logpath,os.O_WRONLY|os.O_EXCL|os.O_CREAT|os.O_NOFOLLOW,0o600),'wb') as log:
        return diagnose_daemon(ctl,conf,p,log,logpath)

def diagnose_daemon(ctl,conf,p,log,logpath):
    env=helper_env()
    daemon=subprocess.Popen(['dockerd','--config-file',str(conf),'--host','unix://'+ctl,'--pidfile','/run/fixture-dockerd.pid','--data-root','/var/lib/docker','--exec-root','/run/ci-exec','--bridge=none','--exec-opt','native.cgroupdriver=cgroupfs','--cgroup-parent','/cutline-ci-'+p.name.split('-')[-1]],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    tail=[b''];lock=threading.Lock()
    reader=threading.Thread(target=drain,args=(daemon.stderr,tail,lock),daemon=True);reader.start()
    # The pipe remains private; no raw daemon line or command environment is ever forwarded.
    stage='starting';success=False;exitcode=None
    try:
        deadline=time.monotonic()+25
        while time.monotonic()<deadline:
            exitcode=daemon.poll()
            if exitcode is not None:stage='exited-before-ready';break
            if Path(ctl).exists():
                stage='socket-observed'
                try:
                    info=subprocess.run(['/usr/bin/docker','--host','unix://'+ctl,'info','--format','{{.DockerRootDir}}'],capture_output=True,text=True,timeout=2)
                except (OSError,subprocess.SubprocessError):pass
                else:
                    if info.returncode==0 and info.stdout.strip()=='/var/lib/docker':
                        need(Path('/run/fixture-dockerd.pid').read_text().strip()==str(daemon.pid),'private daemon pid mismatch')
                        need(os.readlink('/proc/%d/ns/net'%daemon.pid)==ns('net'),'daemon escaped fixture namespace')
                        verify_network();stage='private-api-ready';success=True;break
            time.sleep(.2)
    finally:
        if daemon.poll() is None:
            daemon.terminate()
            try:daemon.wait(12)
            except subprocess.TimeoutExpired:daemon.kill();daemon.wait(5)
        reader.join(timeout=3)
        complete=not reader.is_alive()
        # A surviving child may still hold the pipe: retain bytes already captured, explicitly marked incomplete.
        with lock: raw=tail[0]
        log.write(raw);log.flush()
        need(len(raw)<=LOG_CAP,'diagnostic cap')
        result={'stage':stage,'early_exit':exitcode,'log_complete':complete,'tail_bytes':len(raw),**categories(raw)}
        print('PRIVATE_DAEMON_DIAGNOSTIC '+json.dumps(result,sort_keys=True),flush=True)
        # Exiting the private namespace destroys tmpfs and remaining descendants.
    if not success:raise SystemExit(1)
if __name__=='__main__':
    if len(sys.argv)==1:run()
    elif len(sys.argv)==6 and sys.argv[1]=='inner':inner(*sys.argv[2:])
    else:raise SystemExit('unexpected invocation')

"""Disposable hosted VM only. A second dockerd in new mount/net/PID namespaces. No uplink."""
import json,os,re,socket,stat,subprocess,sys,tempfile,time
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

def run(iid,vid):
    need(os.geteuid()==0 and os.environ.get('CI_FIXTURE_RUNNER')=='github-hosted-arm64','supported runner only')
    need(all(re.fullmatch('sha256:[0-9a-f]{64}',x) for x in (iid,vid)) and iid!=vid,'bad IDs')
    ids=[ns(n) for n in ('net','mnt','pid')]
    with tempfile.TemporaryDirectory(dir='/var/tmp',prefix='cutline-net-ci-') as work:
        p=Path(work);need(p.stat().st_uid==0 and stat.S_IMODE(p.stat().st_mode)==0o700,'private job root')
        # External daemon used only for exporting the two reviewed local build IDs, never for rehearsal.
        out('/usr/bin/docker','--host','unix:///var/run/docker.sock','image','save','--output',str(p/'images.tar'),iid,vid,timeout=240)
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
    daemon=subprocess.Popen(['dockerd','--config-file',str(conf),'--host','unix://'+ctl,'--pidfile','/run/fixture-dockerd.pid','--data-root','/var/lib/docker','--exec-root','/run/ci-exec','--bridge=none','--exec-opt','native.cgroupdriver=cgroupfs','--cgroup-parent','/cutline-ci-'+p.name.split('-')[-1]],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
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
        for image in (iid,vid):need(out(*cli,'image','inspect','--format','{{.Id}}',image)==image,'image load mismatch')
        verify_network()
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

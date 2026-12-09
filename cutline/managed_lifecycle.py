"""Paired native lifecycle; protected host policy plus authenticated local control.

No environment value grants authority. Fixed root-owned policy, a root peer,
source identity, explicit START and pinned SH admission are all mandatory.
This bounded increment keeps paid/public flags off. Docker/host rollout is gated.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import struct
import threading
import time

from .reader_authority import inspect_authority, RECOGNIZED_V1_CONTRACTS, _open_directory

CONTROL = Path('/run/cutline-managed/control.sock')
TICKET = CONTROL.parent / 'ticket.json'
AUTHORITY = Path('/run/cutline-reader')
PATHS = {'data': Path('/data'), 'release': Path('/run/cutline-admission.lock'),
         'owner': Path('/run/cutline-owner.lock'), 'control': CONTROL,
         'authority': AUTHORITY / 'reader-floor.json'}
SCHEMA = 'cutline.managed-control.v1'
FLAGS = ('CUTLINE_ENABLE_LIVE', 'CUTLINE_PUBLIC_LIVE',
         'CUTLINE_ENABLE_TOPIC_SUGGESTIONS', 'CUTLINE_PUBLIC_SIGNUP')


class ManagedUnavailable(RuntimeError):
    pass


class ManagedBusy(ManagedUnavailable):
    pass


def require(ok, reason):
    if not ok:
        raise ManagedUnavailable(reason)


def identity(info):
    return [info.st_dev, info.st_ino, info.st_uid, stat.S_IMODE(info.st_mode)]


def document(raw):
    def pairs(items):
        result = {}
        for k, v in items:
            require(k not in result, 'DUPLICATE_FIELD')
            result[k] = v
        return result
    def bad(value):
        raise ManagedUnavailable('INVALID_CONSTANT')
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=bad)
    except (ValueError, UnicodeError, RecursionError):
        raise ManagedUnavailable('INVALID_DOCUMENT') from None
    require(type(value) is dict, 'INVALID_DOCUMENT')
    return value


def protected_file(path, limit):
    _, dfd, _ = _open_directory(path.parent, 0)
    fd = None
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                and info.st_nlink == 1 and 0 < info.st_size <= limit, 'UNTRUSTED_POLICY')
        raw = os.read(fd, limit + 1)
        def unchanged(other):
            return (identity(other),other.st_size,other.st_mtime_ns,other.st_ctime_ns,other.st_nlink) == (identity(info),info.st_size,info.st_mtime_ns,info.st_ctime_ns,info.st_nlink)
        require(len(raw) == info.st_size and unchanged(os.fstat(fd))
                and unchanged(os.stat(path.name, dir_fd=dfd, follow_symlinks=False)), 'POLICY_CHANGED')
        return raw, (identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    finally:
        if fd is not None:
            os.close(fd)
        os.close(dfd)


def source_digest():
    root = Path(__file__).parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob('*.py')):
        require(not path.is_symlink() and path.is_file(), 'SOURCE_UNTRUSTED')
        raw = path.read_bytes()
        digest.update(path.relative_to(root).as_posix().encode() + b'\0')
        digest.update(len(raw).to_bytes(8, 'big'))
        digest.update(raw)
    return digest.hexdigest()


def pin(path, kind):
    # Parent walks never resolve symlinks or trust app-writable ancestors.
    _, fd, _ = _open_directory(path.parent, 0)
    try:
        info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
    finally:
        os.close(fd)
    types = {'data': stat.S_ISDIR, 'control': stat.S_ISSOCK}
    require(types.get(kind, stat.S_ISREG)(info.st_mode), 'PIN_TYPE')
    require(info.st_uid in ({0, 10001} if kind == 'data' else {0})
            and (stat.S_IMODE(info.st_mode)==0o622 if kind=='control' else not info.st_mode & 0o022), 'PIN_OWNER_MODE')
    if kind != 'data':
        require(info.st_nlink == 1, 'PIN_LINKS')
    return identity(info)


def invocation_deadline(expires_at, *, clock=time.monotonic, wall_clock=time.time):
    # Capture monotonic first: time spent obtaining wall time cannot extend the
    # ticket. This deadline is never reset at START/DATA_READY/COMMIT.
    anchor=clock()
    remaining=expires_at-wall_clock() if type(expires_at) is int else 0
    require(0 < remaining <= 120, 'TICKET_EXPIRED')
    return anchor+remaining


def remaining_invocation(deadline, expires_at, *, clock=time.monotonic, wall_clock=time.time):
    # Wall-clock jumps forward may shorten, never extend, the original budget.
    remaining=min(deadline-clock(),expires_at-wall_clock())
    require(remaining>0, 'TICKET_EXPIRED')
    return remaining


def receive(sock, deadline):
    raw = bytearray()
    while len(raw) < 1024:
        remaining = deadline - time.monotonic()
        require(remaining > 0, 'CONTROL_TIMEOUT')
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(1)
        except socket.timeout:
            raise ManagedUnavailable('CONTROL_TIMEOUT') from None
        require(bool(chunk), 'CONTROL_EOF')
        if chunk == b'\n':
            return document(bytes(raw))
        raw += chunk
    raise ManagedUnavailable('CONTROL_OVERSIZE')


class ManagedLifecycle:
    """Single owner with root-authenticated, one-use boot grant and leased access."""
    def __init__(self, data):
        self.root = CONTROL.parent
        self.data = PATHS['data']
        self.authorized = False
        self.committed = False
        self._condition = threading.Condition()
        self._active = 0
        self._owner = None
        self.sock = None
        self.state = 'new'
        require(Path(data) == self.data, 'DATA_PATH_MISMATCH')
        require(all(os.environ.get(k) == '0' for k in FLAGS), 'PAID_PUBLIC_MUST_BE_OFF')
        require(os.environ.get('CUTLINE_ADMISSION_LOCK') == str(PATHS['release']), 'ADMISSION_MISMATCH')
        raw, self._ticket_identity = protected_file(TICKET, 8192)
        self.digest = hashlib.sha256(raw).hexdigest()
        m = self.manifest = document(raw)
        require(set(m) == {'schema','invocation_id','candidate_id','source_sha256','expires_at',
                          'authority_id','generation','authority_sha256','contracts','pins'}, 'TICKET_FIELDS')
        require(m['schema'] == 'cutline.managed-launch.v1', 'TICKET_SCHEMA')
        for key, n in (('invocation_id',32),('source_sha256',64),('authority_id',32),('authority_sha256',64)):
            require(type(m[key]) is str and re.fullmatch('[a-f0-9]{%d}' % n,m[key]), 'TICKET_IDENTITY')
        require(type(m['candidate_id']) is str and re.fullmatch(r'ghcr\.io/reelfurnace/cutline-studio@sha256:[a-f0-9]{64}',m['candidate_id']), 'CANDIDATE_ID')
        self._deadline=invocation_deadline(m['expires_at'])
        require(type(m['generation']) is int and m['generation'] > 0, 'GENERATION')
        require(type(m['contracts']) is list and m['contracts'] == sorted(set(m['contracts']))
                and bool(m['contracts']) and set(m['contracts']) <= RECOGNIZED_V1_CONTRACTS, 'CONTRACTS')
        require(type(m['pins']) is dict and set(m['pins']) == set(PATHS), 'PIN_FIELDS')
        for k,v in m['pins'].items():
            require(type(v) is list and len(v)==4 and all(type(x) is int and x>=0 for x in v), 'PIN_VALUE')
        require(source_digest() == m['source_sha256'], 'SOURCE_CHANGED')
        self._token = inspect_authority(AUTHORITY, expected_identity=m['authority_id'],
                    minimum_generation=m['generation'], minimum_contracts=frozenset(m['contracts']),
                    supported_contracts=RECOGNIZED_V1_CONTRACTS)
        require(self._token.generation == m['generation'] and self._token.document_sha256 == m['authority_sha256']
                and self._token.required_contracts == frozenset(m['contracts']), 'AUTHORITY_MISMATCH')
        self.validate()

    def validate(self):
        require(all(os.environ.get(k) == '0' for k in FLAGS), 'PAID_PUBLIC_MUST_BE_OFF')
        raw, info = protected_file(TICKET, 8192)
        require(info == self._ticket_identity and hashlib.sha256(raw).hexdigest() == self.digest, 'TICKET_CHANGED')
        for kind,path in PATHS.items():
            require(pin(path,kind) == self.manifest['pins'][kind], 'PIN_CHANGED')
        self._token.assert_current()
        if self._owner is not None:
            require(identity(os.fstat(self._owner)) == self.manifest['pins']['owner'], 'OWNER_CHANGED')

    def frame(self, kind):
        return {'schema':SCHEMA,'type':kind,'invocation_id':self.manifest['invocation_id'],
                'manifest_sha256':self.digest}

    def remaining(self):
        return remaining_invocation(self._deadline,self.manifest['expires_at'])

    def send(self, kind):
        self.sock.settimeout(self.remaining())
        self.sock.sendall(json.dumps(self.frame(kind),separators=(',',':')).encode()+b'\n')

    def begin(self):
        require(self.state == 'new', 'OWNER_SINGLE_USE')
        self.remaining()
        self.validate()
        self._owner = os.open(PATHS['owner'],os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            require(identity(os.fstat(self._owner)) == self.manifest['pins']['owner'],'OWNER_CHANGED')
            fcntl.flock(self._owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.sock = socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
            self.sock.settimeout(min(5,self.remaining()))
            self.sock.connect(str(CONTROL))
            _,uid,_ = struct.unpack('3i',self.sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
            require(uid == 0, 'HOST_PEER_UNTRUSTED')
            self.validate()
            self.state='waiting'
            self.send('CONTROL_READY')
            command=receive(self.sock,self._deadline)
            self.remaining()
            require(command == self.frame('START'), 'START_INVALID')
            self.sock.setblocking(True)
            self.authorized=True
        except BaseException:
            self.state='failed'
            self.close()
            raise

    def status(self):
        with self._condition:
            return {'state':self.state,'owner':self._owner is not None,
                    'mutation_ready':self.state=='ready','control_ready':self.state in ('waiting','starting','ready'),
                    'active_leases':self._active}

    @contextmanager
    def _lease(self, expected):
        fd=None
        with self._condition:
            require(self.authorized and self.state==expected and self._owner is not None,'LIFECYCLE_CLOSED')
            try:
                fd=os.open(PATHS['release'],os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
                require(identity(os.fstat(fd))==self.manifest['pins']['release'],'GATE_CHANGED')
                try:
                    fcntl.flock(fd,fcntl.LOCK_SH|fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ManagedBusy('HOST_EXCLUSION') from None
                self.validate()
                # A dead/closed control peer cannot authorize a later Store open.
                require(self.committed or not self._peer_closed(), 'CONTROL_EOF')
                if not self.committed: self.remaining()
                if expected=='waiting':
                    self.state='starting'
                self._active+=1
            except BaseException as error:
                if fd is not None: os.close(fd)
                if not isinstance(error, ManagedBusy): self.state='failed'
                raise
        try:
            yield
        except GeneratorExit:
            # A normal early WSGI close is cancellation, not authority failure.
            # A delegate close() error replaces GeneratorExit and remains fatal.
            raise
        except BaseException:
            with self._condition: self.state='failed'
            raise
        finally:
            os.close(fd)
            with self._condition:
                self._active-=1
                self._condition.notify_all()

    def _peer_closed(self):
        # MSG_DONTWAIT avoids changing socket timeout shared with control keeper.
        try:
            with socket.socket(fileno=os.dup(self.sock.fileno())) as probe:
                return probe.recv(1,socket.MSG_PEEK|socket.MSG_DONTWAIT) == b''
        except BlockingIOError:
            return False

    def poll_startup(self, callback):
        # START is consumed exactly once; EX contention is terminal, no polling
        # or implicit resume when the host happens to release its lock later.
        with self._lease('waiting'):
            callback()
            with self._condition: self.state='ready'
        return True

    @contextmanager
    def operation(self):
        with self._lease('ready'):
            yield

    def mutate(self, callback):
        with self.operation(): return callback()

    def close_admission(self):
        with self._condition:
            if self.state!='stopped': self.state='draining'

    def drain(self, finalizer, timeout):
        require(type(timeout) in (int,float) and 0<=timeout<=30,'DRAIN_TIMEOUT')
        with self._condition:
            self.close_admission()
            end=time.monotonic()+timeout
            while self._active:
                left=end-time.monotonic()
                if left<=0:return False
                self._condition.wait(left)
            finalizer()  # Failure retains lifetime ownership for retry/host stop.
            self.close()
            self.state='stopped'
            return True

    def close(self):
        if self.sock is not None:
            self.sock.close();self.sock=None
        if self._owner is not None:
            os.close(self._owner);self._owner=None


def _service_loop(stop, callback, interval, on_exit):
    try:
        while not stop.is_set():
            try:
                callback(stop)
            except ManagedBusy:
                pass
            except Exception:
                return
            stop.wait(interval)
    finally:
        # Includes unexpected SystemExit/GeneratorExit: no silent worker death.
        on_exit()


def run_managed(options, password):
    """Actual native entrypoint, with all service construction after START."""
    from .lifecycle_services import create_managed_lifecycle
    from .server import make_server, Server, Quiet
    binding=ManagedLifecycle(options.data)
    services=None
    stop=threading.Event()
    threads=[]
    server=None
    old_handlers={}
    def stop_now(*args):
        binding.close_admission();stop.set()
    try:
        binding.begin()
        services=create_managed_lifecycle(binding,password=password)
        services.poll_services()
        # Listener construction itself is leased, not merely its HTTP handlers.
        with binding.operation():
            server=make_server(options.host,options.port,services,server_class=Server,handler_class=Quiet)
            server.timeout=.2
        def worker():
            _service_loop(stop,services.worker_cycle,.5,stop_now)
        def maintain():
            _service_loop(stop,services.maintenance_once,60,stop_now)
        def control():
            try:
                command=receive(binding.sock,binding._deadline)
                binding.remaining()
                require(command==binding.frame('COMMIT'),'COMMIT_INVALID')
                with binding.operation():
                    with binding._condition:
                        require(binding.state=='ready','COMMIT_STATE')
                        binding.sock.setblocking(True)
                        binding.committed=True
                        binding.send('COMMITTED')
            except BaseException:
                stop_now()
        for fn in (worker,maintain):
            thread=threading.Thread(target=fn,daemon=True)
            if fn is worker: services.studio.worker=thread
            threads.append(thread);thread.start()
        for signum in (signal.SIGTERM,signal.SIGINT):
            old_handlers[signum]=signal.signal(signum,stop_now)
        binding.send('DATA_READY')
        thread=threading.Thread(target=control,daemon=True);threads.append(thread);thread.start()
        while not stop.is_set(): server.handle_request()
    finally:
        stop_now()
        if server is not None: server.server_close()
        for thread in threads[:2]:thread.join(5)
        if services is not None:
            try:
                drained=services.quiesce(10)
            except Exception:
                drained=False
            if not drained:
                # Do not return and drop ownership with live operations. Host
                # must conservatively terminate/reconcile an unresponsive app.
                while True: time.sleep(1)
        else: binding.close()
        for signum,handler in old_handlers.items():signal.signal(signum,handler)

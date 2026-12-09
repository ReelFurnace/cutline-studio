"""Shared #146 service factory for isolated fixtures and protected native binding.

The native factory accepts only a concrete root-authenticated START-authorized
binding. A marker, dictionary or environment value cannot grant authority. The
fixture path retains its original strict offline configuration checks.
"""
from contextlib import AbstractContextManager
import os
from pathlib import Path
from threading import Lock
from typing import Protocol


class ManagedBindingUnavailable(RuntimeError):
    pass


class LeaseBinding(Protocol):
    """Trusted lifecycle binding, not user settings or a request payload.

    operation must hold the shared release lease through context exit; drain
    must retain lifetime ownership until active operations finish AND finalizer
    succeeds. The native implementation is separate from the fixture lease driver.
    """
    root: Path
    def begin(self): ...
    def status(self) -> dict: ...
    def poll_startup(self, callback) -> bool: ...
    def mutate(self, callback): ...
    def operation(self) -> AbstractContextManager: ...
    def drain(self, finalizer, timeout: float) -> bool: ...


def create_managed_lifecycle(binding=None, *, password=None, **untrusted):
    # The concrete binding verifies protected policy and root peer credentials;
    # environment values, fixture bindings and arbitrary dictionaries cannot grant it.
    from .managed_lifecycle import ManagedLifecycle
    if untrusted or type(binding) is not ManagedLifecycle or not binding.authorized:
        raise ManagedBindingUnavailable("PAIRED_HOST_LIFECYCLE_CONTRACT_UNIMPLEMENTED")
    binding.validate()
    return _ServiceFactory(binding.root, binding, validator=binding.validate,
                           data_path=binding.data, password=password)


def _require_fixture_configuration(root):
    if (root.resolve() != root or
            (root / "FIXTURE_ONLY").read_bytes() != b"cutline.lifecycle.fixture.v1\n"):
        raise ManagedBindingUnavailable("ISOLATED_FIXTURE_REQUIRED")
    flags = ("CUTLINE_ENABLE_LIVE", "CUTLINE_PUBLIC_LIVE",
             "CUTLINE_ENABLE_TOPIC_SUGGESTIONS", "CUTLINE_PUBLIC_SIGNUP")
    if any(os.environ.get(flag) != "0" for flag in flags):
        raise ManagedBindingUnavailable("FIXTURE_PAID_AND_PUBLIC_FEATURES_MUST_BE_OFF")
    if os.environ.get("CUTLINE_ADMISSION_LOCK") != str(root / "release.lock"):
        raise ManagedBindingUnavailable("FIXTURE_RELEASE_GATE_MISMATCH")


def _require_existing_fixture_data(root):
    data = root / "data"
    if data.resolve() != data or not data.is_dir():
        raise ManagedBindingUnavailable("ISOLATED_EXISTING_DATA_REQUIRED")


def create_isolated_fixture_lifecycle(root, binding: LeaseBinding):
    """Test composition only; never use as an application/WSGI entry point."""
    root = Path(root).absolute()
    _require_fixture_configuration(root)
    if getattr(binding, "root", None) != root:
        raise ManagedBindingUnavailable("FIXTURE_BINDING_ROOT_MISMATCH")
    _require_existing_fixture_data(root)
    return _ServiceFactory(root, binding)


class _ServiceFactory:
    def __init__(self, root, binding, *, validator=None, data_path=None,
                 password="isolated-lifecycle-fixture"):
        self.root, self.binding = root, binding
        self._validate = validator or self._fixture_validate
        self._data = data_path or root / "data"
        self._password = password
        self.store = self.studio = self.supervisor = None
        self._worker_fence = None
        self._cycle_lock = Lock()
        self._maintenance_lock = Lock()

    def _fixture_validate(self):
        _require_fixture_configuration(self.root)
        if getattr(self.binding, "root", None) != self.root:
            raise ManagedBindingUnavailable("FIXTURE_BINDING_ROOT_MISMATCH")
        _require_existing_fixture_data(self.root)

    def begin_control(self):
        self.binding.begin()

    def readiness(self):
        state = self.binding.status()
        return {**state, "services_ready": self.studio is not None and state["mutation_ready"],
                "listener_started": False, "worker_loop_started": False,
                "managed_activated": False}

    def poll_services(self):
        def construct():
            self._validate()
            # Imports and all mutating constructors occur inside the startup
            # lease, not at module import/control-ready acquisition time.
            from .db import Store
            from .server import Studio
            from .worker_supervisor import Supervisor
            from .v3.integration import worker_factory
            store = Store(self._data, require_existing=True)
            studio = Studio(store, self._password)
            supervisor = Supervisor(studio, engine_factory=worker_factory(studio))
            fence = supervisor.fence()
            fence.__enter__()
            # Retain acquired cleanup even if bootstrap AND its first cleanup
            # both fail; drain must not release lifetime ownership prematurely.
            self._worker_fence = fence
            try:
                # Existing serve() bootstraps before its per-cycle gate. This
                # seam explicitly places that same operation under the lease.
                studio.tenants.admission.bootstrap()
            except BaseException:
                fence.__exit__(None, None, None)
                self._worker_fence = None
                raise
            studio.supervisor = supervisor
            self.store, self.studio, self.supervisor = store, studio, supervisor
        return self.binding.poll_startup(construct)

    def _services(self):
        self._validate()
        if self.studio is None:
            raise ManagedBindingUnavailable("SERVICES_NOT_CONSTRUCTED")

    def __call__(self, environ, start_response):
        # WSGI can be lazy/streaming. The lease covers dispatch, iteration and
        # iterable.close(), not just return of Studio's iterable.
        def response():
            with self.binding.operation():
                self._services()
                iterable = self.studio(environ, start_response)
                try:
                    for chunk in iterable:
                        yield chunk
                finally:
                    close = getattr(iterable, "close", None)
                    if close is not None:
                        close()
        return response()

    def worker_cycle(self, stop):
        def cycle():
            self._services()
            if stop.is_set() or not self._cycle_lock.acquire(blocking=False):
                return False
            try:
                return self.supervisor.cycle(stop)
            finally:
                self._cycle_lock.release()
        return self.binding.mutate(cycle)

    def maintenance_once(self, stop):
        def maintain():
            self._services()
            if stop.is_set() or not self._maintenance_lock.acquire(blocking=False):
                return
            try:
                self.studio.maintain_google_accounts(stop)
            finally:
                self._maintenance_lock.release()
        return self.binding.mutate(maintain)

    def quiesce(self, timeout=0):
        def finish():
            # The binding must still own the lifetime lock here, after active
            # WSGI/worker/maintenance leases drain. Release Supervisor's own
            # original worker fence before allowing a new lifecycle owner.
            if self._worker_fence is not None:
                self._worker_fence.__exit__(None, None, None)
                self._worker_fence = None
            self.store = self.studio = self.supervisor = None
        return self.binding.drain(finish, timeout)

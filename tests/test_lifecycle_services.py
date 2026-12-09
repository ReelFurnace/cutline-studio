"""Real service-composition evidence; paired managed host activation stays absent."""
from contextlib import contextmanager
import base64
import fcntl
import json
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cutline.admission import AdmissionIndex
from cutline.db import Store
from cutline.lifecycle_services import (
    ManagedBindingUnavailable, create_managed_lifecycle, create_isolated_fixture_lifecycle)
from cutline.reader_authority import ReaderAuthorityUnavailable
from tools.v3_lifecycle_handshake_fixture import (
    FixtureLifecycle, FixtureProtocolError, GateBusy, OwnerBusy, MARKER, host_exclusion)

BASE = Path(__file__).resolve().parents[1]


class FixtureBinding(FixtureLifecycle):
    """Reference lease driver only; not a managed host-protocol implementation."""
    @contextmanager
    def operation(self):
        fd = self._enter("ready")
        try:
            self._token.assert_current()
            yield
        except GeneratorExit:
            # Closing a WSGI generator normally must release its lease without
            # converting ordinary stream cancellation into global failure.
            raise
        except BaseException:
            self._failed()
            raise
        finally:
            self._leave(fd)

    def drain(self, finalizer, timeout=0):
        if type(timeout) not in (int, float) or not 0 <= timeout <= 5:
            raise FixtureProtocolError("Bounded fixture timeout required")
        with self._condition:
            if self.state == "stopped":
                return True
            self.state = "draining"
            deadline = time.monotonic() + timeout
            while self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            try:
                finalizer()
            except BaseException:
                self.state = "failed"
                raise
            if self._owner_fd is not None:
                os.close(self._owner_fd)
                self._owner_fd = None
            self.state = "stopped"
            return True


class LifecycleServiceFactoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="service-factory-fixture-", dir=BASE)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "FIXTURE_ONLY").write_bytes(MARKER)
        for name in ("owner.lock", "release.lock"):
            (self.root / name).write_bytes(b"")
            (self.root / name).chmod(0o600)
        (self.root / "authority").mkdir(mode=0o700)
        self.document = {"schema_version": "cutline.reader-authority.v1", "authority_id": "a" * 32,
                         "generation": 3, "required_contracts": ["cutline.execution.v1", "cutline.director-execution.v1"]}
        self.write_authority()
        self.policy = {"expected_identity": "a" * 32, "minimum_generation": 3,
                       "minimum_contracts": frozenset(self.document["required_contracts"]),
                       "supported_contracts": frozenset(self.document["required_contracts"]),
                       "expected_owner": os.getuid()}
        self.enterContext(patch.dict(os.environ, {
            "PATH": os.defpath, "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_PUBLIC_LIVE": "0",
            "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0", "CUTLINE_PUBLIC_SIGNUP": "0",
            "CUTLINE_ADMISSION_LOCK": str(self.root / "release.lock"),
            "PYTHONDONTWRITEBYTECODE": "1"}, clear=True))
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("No fixture network")))
        self.store = Store(self.root / "data")

    def write_authority(self):
        path = self.root / "authority/reader-floor.json"
        path.write_text(json.dumps(self.document)); path.chmod(0o600)

    def factory(self):
        binding = FixtureBinding(self.root, self.policy)
        factory = create_isolated_fixture_lifecycle(self.root, binding)
        self.addCleanup(factory.quiesce)
        return factory

    def ready(self):
        factory = self.factory()
        factory.begin_control()
        self.assertTrue(factory.poll_services())
        return factory

    @staticmethod
    def environ(path="/healthz"):
        return {"PATH_INFO": path, "REQUEST_METHOD": "GET", "QUERY_STRING": "",
                "HTTP_AUTHORIZATION": "Basic " + base64.b64encode(b"owner:isolated-lifecycle-fixture").decode(),
                "HTTP_HOST": "localhost", "wsgi.url_scheme": "http"}

    def test_managed_constructor_hard_refuses_without_any_store_or_threads(self):
        with patch("cutline.db.Store") as store, patch("threading.Thread.start") as thread, \
             patch.dict(os.environ, {"CUTLINE_MANAGED_LIFECYCLE": "1"}):
            with self.assertRaisesRegex(ManagedBindingUnavailable, "PAIRED_HOST"):
                create_managed_lifecycle(authority=self.root, qualified=True)
            store.assert_not_called(); thread.assert_not_called()

    def test_fixture_cannot_enable_paid_or_use_a_different_release_gate(self):
        for changes in ({"CUTLINE_ENABLE_LIVE": "1"}, {"CUTLINE_PUBLIC_SIGNUP": "1"},
                        {"CUTLINE_ADMISSION_LOCK": str(self.root / "wrong")}):
            with self.subTest(changes=changes), patch.dict(os.environ, changes), \
                 patch("cutline.db.Store") as store:
                with self.assertRaises(ManagedBindingUnavailable):
                    self.factory()
                store.assert_not_called()

    def test_host_exclusive_control_boot_does_not_construct_services_or_start_threads(self):
        factory = self.factory()
        with host_exclusion(self.root), patch("cutline.db.Store") as store, \
             patch("threading.Thread.start") as threads:
            factory.begin_control()
            self.assertTrue(factory.readiness()["control_ready"])
            self.assertFalse(factory.poll_services())
            self.assertFalse(factory.readiness()["services_ready"])
            store.assert_not_called(); threads.assert_not_called()
        self.assertTrue(factory.poll_services())
        status = factory.readiness()
        self.assertTrue(status["services_ready"])
        self.assertFalse(status["listener_started"])
        self.assertFalse(status["worker_loop_started"])
        self.assertFalse(status["managed_activated"])

    def test_unsupported_authority_refuses_real_service_construction(self):
        self.document["required_contracts"] = ["cutline.execution.v2"]; self.write_authority()
        factory = self.factory(); factory.begin_control()
        before = self.store.db.read_bytes()
        with patch("cutline.db.Store") as store, patch("sqlite3.connect") as sql, \
             patch("cutline.server.Studio") as studio:
            with self.assertRaises(ReaderAuthorityUnavailable):
                factory.poll_services()
            store.assert_not_called(); sql.assert_not_called(); studio.assert_not_called()
        self.assertEqual(before, self.store.db.read_bytes())

    def test_constructor_bootstrap_and_existing_worker_fence_are_under_startup_lease(self):
        factory = self.factory(); factory.begin_control()
        original = AdmissionIndex.bootstrap
        seen = []
        def bootstrap(index):
            with self.assertRaises(GateBusy):
                with host_exclusion(self.root):
                    self.fail("Unprotected admission bootstrap")
            seen.append("bootstrap")
            return original(index)
        with patch.object(AdmissionIndex, "bootstrap", bootstrap), patch("threading.Thread.start") as threads:
            self.assertTrue(factory.poll_services())
            threads.assert_not_called()
        self.assertEqual(seen, ["bootstrap"])
        self.assertIsNotNone(factory.supervisor._fd)
        self.assertIs(factory.studio.supervisor, factory.supervisor)

    def test_duplicate_owner_prevents_second_store_and_supervisor(self):
        first = self.ready(); second = self.factory()
        with patch("cutline.db.Store") as store:
            with self.assertRaises(OwnerBusy):
                second.begin_control()
            store.assert_not_called()
        self.assertTrue(first.quiesce())
        replacement = self.ready()
        self.assertTrue(replacement.readiness()["services_ready"])

    def test_actual_health_and_workspace_get_preserve_wsgi_and_are_leased(self):
        factory = self.ready()
        for path in ("/healthz", "/api/workspaces"):
            headers = []
            result = factory(self.environ(path), lambda *args: headers.append(args))
            with host_exclusion(self.root):
                with self.assertRaises(GateBusy):
                    next(result)
            # A busy lease did not call application/start_response.
            self.assertEqual(headers, [])
            headers = []
            body = b"".join(factory(self.environ(path), lambda *args: headers.append(args)))
            self.assertTrue(headers[0][0].startswith("200"), headers)
            self.assertIsInstance(json.loads(body), (dict, list))

    def test_wsgi_stream_and_close_remain_leased_until_finalization(self):
        factory = self.ready()
        events = []
        class Stream:
            def __iter__(self):
                yield b"part-one"
                yield b"part-two"
            def close(inner):
                with self.assertRaises(GateBusy):
                    with host_exclusion(self.root):
                        self.fail("Stream close lost lease")
                events.append("closed")
        original_studio = factory.studio
        factory.studio = lambda env, start: Stream()
        result = factory({}, lambda *args: None)
        self.assertEqual(next(result), b"part-one")
        try:
            with self.assertRaises(GateBusy):
                with host_exclusion(self.root):
                    self.fail("Host entered during lazy WSGI")
            self.assertFalse(factory.quiesce(timeout=0))
            self.assertIsNotNone(factory.supervisor._fd)
            competitor = FixtureBinding(self.root, self.policy)
            with self.assertRaises(OwnerBusy):
                competitor.begin()
        finally:
            result.close()
            factory.studio = original_studio
        self.assertEqual(events, ["closed"])
        self.assertTrue(factory.quiesce())

    def test_wsgi_self_iterator_close_runs_once_under_the_lease(self):
        factory = self.ready()
        closes = []
        class Stream:
            def __iter__(inner):
                return inner
            def __next__(inner):
                return b"chunk"
            def close(inner):
                with self.assertRaises(GateBusy):
                    with host_exclusion(self.root):
                        self.fail("Iterator close escaped lease")
                closes.append("closed")
        factory.studio = lambda env, start: Stream()
        response = factory({}, lambda *args: None)
        self.assertEqual(next(response), b"chunk")
        response.close()
        self.assertEqual(closes, ["closed"])
        self.assertEqual(factory.binding.state, "ready")

    def test_wsgi_close_failure_releases_lease_but_retains_failed_owner(self):
        factory = self.ready()
        closes = []
        class Stream:
            def __iter__(inner):
                return inner
            def __next__(inner):
                return b"chunk"
            def close(inner):
                closes.append("closed")
                raise RuntimeError("fixture close failed")
        factory.studio = lambda env, start: Stream()
        response = factory({}, lambda *args: None)
        next(response)
        with self.assertRaisesRegex(RuntimeError, "close failed"):
            response.close()
        self.assertEqual(closes, ["closed"])
        self.assertEqual(factory.binding.status()["active_leases"], 0)
        self.assertEqual(factory.binding.state, "failed")
        competitor = FixtureBinding(self.root, self.policy)
        with self.assertRaises(OwnerBusy):
            competitor.begin()
        self.assertTrue(factory.quiesce())

    def test_closing_unstarted_wsgi_generator_has_no_application_effect(self):
        factory = self.ready()
        with patch.object(factory.studio, "_dispatch") as dispatch:
            response = factory(self.environ(), lambda *args: None)
            response.close()
            dispatch.assert_not_called()
        self.assertEqual(factory.binding.status()["active_leases"], 0)

    def test_worker_cycle_and_maintenance_have_independent_short_leases(self):
        factory = self.ready(); stop = threading.Event()
        # Existing real cycle and maintenance use disposable empty accounts.
        self.assertIsInstance(factory.worker_cycle(stop), bool)
        factory.maintenance_once(stop)
        with host_exclusion(self.root):
            with self.assertRaises(GateBusy):
                factory.worker_cycle(stop)
            with self.assertRaises(GateBusy):
                factory.maintenance_once(stop)
        with patch.object(factory.supervisor, "cycle") as cycle, \
             patch.object(factory.studio, "maintain_google_accounts") as maintenance:
            stop.set()
            self.assertFalse(factory.worker_cycle(stop))
            factory.maintenance_once(stop)
            cycle.assert_not_called(); maintenance.assert_not_called()

    def test_stale_authority_stops_get_worker_and_maintenance_before_application(self):
        for operation in ("GET", "worker", "maintenance"):
            factory = self.ready()
            with host_exclusion(self.root):
                self.document["generation"] += 1; self.write_authority()
            with patch.object(factory.studio, "_dispatch") as dispatch, \
                 patch.object(factory.supervisor, "cycle") as cycle, \
                 patch.object(factory.studio, "maintain_google_accounts") as maintenance:
                with self.assertRaises(ReaderAuthorityUnavailable):
                    if operation == "GET":
                        list(factory(self.environ(), lambda *args: None))
                    elif operation == "worker":
                        factory.worker_cycle(threading.Event())
                    else:
                        factory.maintenance_once(threading.Event())
                dispatch.assert_not_called(); cycle.assert_not_called(); maintenance.assert_not_called()
            factory.quiesce()

    def test_worker_fence_closes_before_lifecycle_ownership_is_released(self):
        factory = self.ready()
        context = factory._worker_fence
        original = context.__exit__
        seen = []
        def finish(*args):
            self.assertIsNotNone(factory.binding._owner_fd)
            self.assertEqual(factory.binding.status()["active_leases"], 0)
            seen.append("closed-before-owner")
            return original(*args)
        with patch.object(context, "__exit__", side_effect=finish):
            self.assertTrue(factory.quiesce())
        self.assertEqual(seen, ["closed-before-owner"])
        self.assertIsNone(factory.binding._owner_fd)
        self.assertIsNone(factory.studio)

    def test_failed_bootstrap_releases_worker_fence_but_holds_owner_until_quiesce(self):
        factory = self.factory(); factory.begin_control()
        with patch.object(AdmissionIndex, "bootstrap", side_effect=RuntimeError("fixture bootstrap failed")):
            with self.assertRaisesRegex(RuntimeError, "bootstrap failed"):
                factory.poll_services()
        fd = os.open(self.root / "data/worker.lock", os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        other = FixtureBinding(self.root, self.policy)
        with self.assertRaises(OwnerBusy):
            other.begin()
        self.assertTrue(factory.quiesce())

    def test_failed_resource_finalizer_keeps_lifecycle_owner_until_repaired(self):
        factory = self.ready()
        with patch.object(factory._worker_fence, "__exit__", side_effect=RuntimeError("fixture cleanup failure")):
            with self.assertRaisesRegex(RuntimeError, "cleanup failure"):
                factory.quiesce()
        self.assertIsNotNone(factory.binding._owner_fd)
        other = FixtureBinding(self.root, self.policy)
        with self.assertRaises(OwnerBusy):
            other.begin()
        self.assertTrue(factory.quiesce())

    def test_fixture_binding_cannot_guard_a_different_data_root(self):
        binding = FixtureBinding(self.root, self.policy)
        binding.root = self.root / "different"
        with patch("cutline.db.Store") as store:
            with self.assertRaisesRegex(ManagedBindingUnavailable, "ROOT_MISMATCH"):
                create_isolated_fixture_lifecycle(self.root, binding)
            store.assert_not_called()

    def test_changed_fixture_data_target_refuses_before_store_or_sqlite(self):
        factory = self.factory(); factory.begin_control()
        data = self.root / "data"
        before = self.store.db.read_bytes()
        data.rename(self.root / "retained-data")
        other = self.root / "other-empty-fixture"
        other.mkdir()
        data.symlink_to(other, target_is_directory=True)
        with patch("cutline.db.Store") as store, patch("sqlite3.connect") as sql:
            with self.assertRaisesRegex(ManagedBindingUnavailable, "EXISTING_DATA"):
                factory.poll_services()
            store.assert_not_called(); sql.assert_not_called()
        self.assertEqual(before, (self.root / "retained-data" / self.store.db.name).read_bytes())
        self.assertEqual(list(other.iterdir()), [])

    def test_worker_and_maintenance_each_refuse_overlapping_invocations(self):
        factory = self.ready(); stop = threading.Event()
        for method, target, attribute in (
            (factory.worker_cycle, factory.supervisor, "cycle"),
            (factory.maintenance_once, factory.studio, "maintain_google_accounts"),
        ):
            with self.subTest(method=attribute):
                entered = threading.Event(); release = threading.Event()
                errors = []
                def blocked(_stop):
                    entered.set()
                    if not release.wait(3):
                        raise AssertionError("Fixture invocation was not released")
                    return True
                def run():
                    try:
                        method(stop)
                    except BaseException as exc:
                        errors.append(exc)
                with patch.object(target, attribute, side_effect=blocked) as call:
                    thread = threading.Thread(target=run)
                    thread.start()
                    try:
                        self.assertTrue(entered.wait(2))
                        self.assertFalse(method(stop))
                        self.assertEqual(call.call_count, 1)
                        self.assertEqual(factory.binding.state, "ready")
                    finally:
                        release.set(); thread.join(3)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual(errors, [])
                    method(stop)
                    self.assertEqual(call.call_count, 2)

    def test_failed_bootstrap_and_cleanup_keep_recoverable_fence_and_owner(self):
        factory = self.factory(); factory.begin_control()
        from cutline.worker_supervisor import Supervisor
        original = Supervisor.fence
        saved = []
        def capture(supervisor):
            context = original(supervisor)
            saved.append(context)
            # Fail cleanup without releasing the real acquired worker lock.
            context.__exit__ = lambda *args: (_ for _ in ()).throw(RuntimeError("cleanup failed"))
            return context
        with patch.object(Supervisor, "fence", capture), patch.object(
                AdmissionIndex, "bootstrap", side_effect=RuntimeError("bootstrap failed")):
            with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
                factory.poll_services()
        self.assertIs(factory._worker_fence, saved[0])
        self.assertIsNone(factory.studio)
        with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
            factory.quiesce()
        self.assertIsNotNone(factory.binding._owner_fd)
        other = FixtureBinding(self.root, self.policy)
        with self.assertRaises(OwnerBusy):
            other.begin()
        fd = os.open(self.root / "data/worker.lock", os.O_RDONLY)
        try:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        del saved[0].__exit__  # Restore the real context-manager cleanup.
        self.assertTrue(factory.quiesce())
        self.assertIsNone(factory._worker_fence)
        self.assertIsNone(factory.binding._owner_fd)

    def test_cancel_waiting_factory_never_constructs_services(self):
        factory = self.factory()
        with host_exclusion(self.root), patch("cutline.db.Store") as store:
            factory.begin_control()
            self.assertFalse(factory.poll_services())
            self.assertTrue(factory.quiesce())
            with self.assertRaises(FixtureProtocolError):
                factory.poll_services()
            store.assert_not_called()


if __name__ == "__main__":
    unittest.main()

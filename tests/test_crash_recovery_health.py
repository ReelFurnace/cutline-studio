"""The Studio GET is real in the WSGI test; the external evidence is synthetic."""
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

from crash_health_fixture import ControlEvent, HealthSample, Lifetime, MAX_BODY, assess


PROCESS = Lifetime("a" * 64, "01234567-89ab-cdef-0123-456789abcdef", 230, 999)
COMMIT = ControlEvent(PROCESS, 3, "COMMITTED")
GOOD = HealthSample(PROCESS, 4, 200, "application/json",
                    b'{"status":"ok","worker":"ready","deferred_workspaces":0}')
PASS = "bound-health-sample-only"


class BoundHealthChecks(unittest.TestCase):
    def test_requires_independently_supplied_matching_container_and_lifetime(self):
        self.assertEqual(assess(PROCESS, COMMIT, GOOD), PASS)
        for other in (None, replace(PROCESS, cid="b" * 64),
                      replace(PROCESS, boot_id="fedcba98-7654-3210-fedc-ba9876543210"),
                      replace(PROCESS, pid=231), replace(PROCESS, start_ticks=1000)):
            for args in ((other, COMMIT, GOOD), (PROCESS, replace(COMMIT, subject=other), GOOD),
                         (PROCESS, COMMIT, replace(GOOD, responder=other))):
                with self.subTest(args=args):
                    self.assertEqual(assess(*args), "hold-identity")
        for invalid in (replace(PROCESS, cid="aaa"), replace(PROCESS, boot_id="unknown"),
                        replace(PROCESS, pid=True), replace(PROCESS, start_ticks=0)):
            self.assertEqual(assess(invalid, replace(COMMIT, subject=invalid),
                                    replace(GOOD, responder=invalid)), "hold-identity")
        self.assertEqual(assess(PROCESS, None, GOOD), "hold-identity")
        self.assertEqual(assess(PROCESS, COMMIT, None), "hold-identity")

    def test_sample_must_be_after_explicit_committed_event(self):
        for event in ("", "START", "DATA_READY", "COMMIT"):
            self.assertEqual(assess(PROCESS, replace(COMMIT, event=event), GOOD), "hold-commit-order")
        for a, b in ((4, 4), (5, 4), (True, 4), (0, 4), (3, None)):
            self.assertEqual(assess(PROCESS, replace(COMMIT, ordinal=a),
                                    replace(GOOD, ordinal=b)), "hold-commit-order")

    def test_only_bounded_unambiguous_utf8_json_response_accepted(self):
        for code, media in ((503, "application/json"), (200, "text/html"), (200.0, GOOD.media_type)):
            self.assertEqual(assess(PROCESS, COMMIT, replace(GOOD, status_code=code,
                                                             media_type=media)), "hold-http")
        for raw in (b"", GOOD.body + b" " * MAX_BODY, b"\xff", b"{",
                    GOOD.body[:-1] + b',"status":"ok"}', b'{"n":NaN}', GOOD.body + GOOD.body):
            self.assertEqual(assess(PROCESS, COMMIT, replace(GOOD, body=raw)), "hold-health-body")

    def test_strict_shape_and_honest_worker_readiness(self):
        for change in ({"deferred_workspaces": True}, {"deferred_workspaces": 0.0},
                       {"deferred_workspaces": "0"}, {"deferred_workspaces": 1},
                       {"deferred_workspaces": -1}, {"worker": "degraded"},
                       {"status": "failed"}, {"new_field": "unexpected"}):
            raw = json.dumps({**json.loads(GOOD.body), **change}).encode()
            self.assertEqual(assess(PROCESS, COMMIT, replace(GOOD, body=raw)), "hold-worker-readiness")
        for raw in (b"null", b"[]", b'{"status":"ok"}'):
            self.assertEqual(assess(PROCESS, COMMIT, replace(GOOD, body=raw)), "hold-worker-readiness")

    def test_actual_wsgi_health_handler_on_disposable_store_without_worker_cycle(self):
        from cutline.db import Store
        from cutline.server import Studio
        from cutline.worker_supervisor import Supervisor
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            studio = Studio(Store(Path(tmp)), "offline-test")

            def capture():
                env, response = {}, []
                setup_testing_defaults(env)
                env.update(REQUEST_METHOD="GET", PATH_INFO="/healthz")
                body = b"".join(studio(env, lambda s, h: response.append((s, dict(h)))))
                (status, headers), = response
                return replace(GOOD, status_code=int(status.split()[0]),
                               media_type=headers["Content-Type"], body=body)

            # No supervisor: HTTP 200 without any worker readiness fields.
            sample = capture()
            self.assertEqual((sample.status_code, json.loads(sample.body)), (200, {"status": "ok"}))
            self.assertEqual(assess(PROCESS, COMMIT, sample), "hold-worker-readiness")

            # Distinct real but idle thread: no generation or real worker cycle.
            stop = threading.Event()
            studio.worker = threading.Thread(target=stop.wait, args=(15,), daemon=True)
            studio.supervisor = Supervisor(studio)
            studio.worker.start()
            try:
                self.assertEqual(assess(PROCESS, COMMIT, capture()), PASS)
                studio.supervisor.faults[("synthetic", "workspace")] = object()
                degraded = capture()
                self.assertEqual((degraded.status_code, json.loads(degraded.body)), (200, {
                    "status": "ok", "worker": "degraded", "deferred_workspaces": 1}))
                self.assertEqual(assess(PROCESS, COMMIT, degraded), "hold-worker-readiness")
            finally:
                stop.set()
                studio.worker.join(5)
            unavailable = capture()
            self.assertEqual((unavailable.status_code, json.loads(unavailable.body)),
                             (503, {"status": "worker unavailable"}))
            self.assertEqual(assess(PROCESS, COMMIT, unavailable), "hold-http")


if __name__ == "__main__":
    unittest.main()

"""Actual python -m refusal before SQLite; no positive managed startup claim."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from cutline.db import Store

ROOT = Path(__file__).resolve().parents[1]
CODE = "MANAGED_LIFECYCLE_UNAVAILABLE"
# Loaded by the child interpreter before importing cutline.server, not patched
# into server.main after import. No data listener/worker can escape this probe.
EARLY_OBSERVER = r'''
import os, sys
from pathlib import Path
log = Path(os.environ["QUALIFICATION_LOG"])
data = Path(os.environ["QUALIFICATION_DATA"]).resolve()
def record(event):
    with log.open("a") as stream:
        stream.write(event + "\n")
def audit(event, args):
    if event == "sqlite3.connect":
        record("sqlite")
        if os.environ.get("QUALIFICATION_ALLOW_LEGACY") != "1":
            raise RuntimeError("Unexpected SQLite before managed refusal")
    elif event == "os.mkdir":
        path = Path(os.fsdecode(args[0])).absolute()
        if path == data or data in path.parents:
            record("data-mkdir")
            if os.environ.get("QUALIFICATION_ALLOW_LEGACY") != "1":
                raise RuntimeError("Unexpected data creation before managed refusal")
    elif event.startswith("socket."):
        record("socket")
        raise SystemExit(77)  # Legacy positive boundary: stop before socket/worker.
    elif event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"):
        record("external-process")
        raise RuntimeError("No child external dispatch")
sys.addaudithook(audit)
import threading
def no_thread(*args, **kwargs):
    record("worker")
    raise RuntimeError("No child worker")
threading.Thread.start = no_thread
'''


class NativeLifecycleRefusalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="native-refusal-fixture-", dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.observe = self.root / "observer"; self.observe.mkdir()
        (self.observe / "sitecustomize.py").write_text(EARLY_OBSERVER)
        self.data = self.root / "data"
        self.log = self.root / "events.log"
        self.env = {"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONPATH": str(self.observe), "QUALIFICATION_LOG": str(self.log),
                    "QUALIFICATION_DATA": str(self.data), "CUTLINE_ENABLE_LIVE": "0",
                    "CUTLINE_PUBLIC_LIVE": "0", "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0",
                    "CUTLINE_PUBLIC_SIGNUP": "0"}
        self.enterContext(patch.dict(os.environ, {k:v for k,v in self.env.items()
                                                 if k not in ("PYTHONPATH",)}, clear=True))

    def child(self, controls, *, legacy=False, cwd=ROOT):
        self.log.unlink(missing_ok=True)
        env = {**self.env, **controls, "QUALIFICATION_ALLOW_LEGACY": "1" if legacy else "0"}
        return subprocess.run([sys.executable, "-m", "cutline.server", "--data", str(self.data)],
                              cwd=cwd, env=env, capture_output=True, text=True, timeout=8)

    def snapshot(self):
        return {str(p.relative_to(self.data)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.data.rglob("*") if p.is_file()} if self.data.exists() else {}

    def paid_fixture(self):
        store = Store(self.data)
        with store.tx() as cx:
            cx.execute("INSERT INTO runs(id,state,topic,voice,mode,cap) VALUES "
                       "('synthetic-held','hold','Offline fixture','Kore','fixture',200)")
            cx.execute("INSERT INTO steps(run_id,name,ordinal,state,provider,request_id,ceiling) VALUES "
                       "('synthetic-held','shot 1',1,'accepted','gemini','fictional-accepted-operation',24)")
            cx.execute("INSERT INTO steps(run_id,name,ordinal,state,provider,request_id,ceiling) VALUES "
                       "('synthetic-held','script',0,'uncertain','gemini',NULL,10)")
            cx.execute("INSERT INTO budget_records(run_id,step,ceiling,disposition) VALUES "
                       "('synthetic-held','shot 1',24,'exposure'),('synthetic-held','script',10,'reserved')")
        return store

    @staticmethod
    def paid_rows(store):
        with store.tx(False) as cx:
            return {table: [tuple(row) for row in cx.execute(f"SELECT * FROM {table} ORDER BY 1,2")]
                    for table in ("runs", "steps", "budget_records")}

    def assert_refused(self, controls):
        before = self.snapshot()
        result = self.child(controls)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(CODE, result.stderr)
        self.assertNotIn("private-control-value", result.stderr)
        self.assertFalse(self.log.exists(), self.log.read_text() if self.log.exists() else "")
        self.assertEqual(before, self.snapshot())

    def test_explicit_managed_invalid_or_blank_mode_refuses_before_absent_data(self):
        for value in ("managed", "", "MANAGED", "unknown", " legacy", "0", "private-control-value"):
            with self.subTest(value=value):
                self.assert_refused({"CUTLINE_LIFECYCLE_MODE": value})
                self.assertFalse(self.data.exists())

    def test_any_reserved_control_even_empty_or_false_refuses_without_mode(self):
        for name in ("CUTLINE_MANAGED_LIFECYCLE", "CUTLINE_MANAGED_UNKNOWN",
                     "CUTLINE_READER_AUTHORITY", "CUTLINE_READER_AUTHORITY_OWNER",
                     "CUTLINE_LIFECYCLE_CONTROL_FD", "CUTLINE_LIFECYCLE_SESSION"):
            for value in ("", "0", "private-control-value"):
                with self.subTest(name=name, value=value):
                    self.assert_refused({name: value})
                    self.assertFalse(self.data.exists())

    def test_apparently_complete_or_contradictory_configuration_never_grants_authority(self):
        controls = {"CUTLINE_LIFECYCLE_MODE": "managed", "CUTLINE_LIFECYCLE_CONTROL_FD": "3",
                    "CUTLINE_LIFECYCLE_SESSION": "a" * 32, "CUTLINE_READER_AUTHORITY": "private-control-value"}
        self.assert_refused(controls)
        self.assert_refused({**controls, "CUTLINE_LIFECYCLE_MODE": "legacy"})
        self.assertFalse(self.data.exists())

    def test_refusal_leaves_actual_accepted_uncertain_and_budget_rows_byte_exact(self):
        store = self.paid_fixture(); before = self.paid_rows(store)
        for controls in ({"CUTLINE_LIFECYCLE_MODE": "managed"}, {"CUTLINE_READER_AUTHORITY": ""},
                         {"CUTLINE_LIFECYCLE_MODE": "legacy", "CUTLINE_MANAGED_LIFECYCLE": "0"}):
            self.assert_refused(controls)
            self.assertEqual(self.paid_rows(store), before)

    def test_unactivated_defaults_and_explicit_legacy_keep_prior_store_path_and_rows(self):
        store = self.paid_fixture(); before = self.paid_rows(store)
        gate = self.root / "existing-admission.lock"; gate.touch(mode=0o600)
        # Existing admission is intentionally NOT a reserved managed control.
        for controls in ({"CUTLINE_ADMISSION_LOCK": str(gate)},
                         {"CUTLINE_ADMISSION_LOCK": str(gate), "CUTLINE_LIFECYCLE_MODE": "legacy"}):
            result = self.child(controls, legacy=True)
            self.assertEqual(result.returncode, 77, result.stderr)
            events = self.log.read_text().splitlines()
            self.assertIn("sqlite", events)
            self.assertEqual(events[-1], "socket")
            self.assertNotIn("worker", events)
            self.assertNotIn(CODE, result.stderr)
            self.assertEqual(self.paid_rows(store), before)


if __name__ == "__main__":
    unittest.main()

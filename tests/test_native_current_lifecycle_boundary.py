"""Independent native negative witnesses on the exact WSGI transport candidate.

This file is NOT the historical suite. It repeats the native observations on
the current unmarked development server and helper. Enrolled restore copies
are refused separately in test_restore_entry; these probes have no enrollment.
A passing test documents the previous native gap; it does not install managed
startup, qualify ARM64 or prove deployment/rollback safety.
"""
import ast
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from native_server_compat import checked_retained_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PINS = {
    "cutline/restore_gate.py": "5017755f64465306c74850504fa64e4fdf5711096d017d6f14ff72c5b808bce9",
    "cutline/v3/api.py": "67b08a5989e875a9aa6407f0caf0dd6469fcba7f7c2c1495f3b38056a8e734dc",
    "deploy/node404/deploy-cutline": "7b5f82681c7e2481873fce30c53a1d637aae8203d7b397726ecbed16390d6f47",
}
MARKER = b"cutline.native-boundary.disposable.v1\n"


def exact_sources():
    # Preserve the original current-server byte witness, and assert the
    # executable candidate remains identical outside its WSGI dispatcher.
    checked_retained_server(ROOT)
    for name, digest in PINS.items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise AssertionError("Native evidence source changed: " + name)


def helper():
    exact_sources()
    module = types.ModuleType("native_boundary_helper")
    path = ROOT / "deploy/node404/deploy-cutline"
    exec(compile(path.read_text(), str(path), "exec"), module.__dict__)
    return module


def probe(mode, root):
    """Child entry: real application calls; only boundary observation is patched."""
    exact_sources()
    root = Path(root).resolve()
    if root.parent != ROOT or not root.name.startswith("native-boundary-"):
        raise AssertionError("Disposable root required")
    if (root / "FIXTURE_ONLY").read_bytes() != MARKER:
        raise AssertionError("Disposable marker required")
    events = {"network_attempts": 0, "authority_reads": 0, "sql_writes": 0,
              "sqlite_connections": 0, "admission_results": [], "listener_boundary": False}
    def audit(event, args):
        if event.startswith("socket.") or event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"):
            events["network_attempts"] += 1
            raise AssertionError("No network or descendant process allowed")
        if event == "open" and isinstance(args[0], (str, bytes)):
            if "reader-floor.json" in os.fsdecode(args[0]):
                events["authority_reads"] += 1
    sys.addaudithook(audit)
    from cutline import server
    if mode == "shared":
        with server.admission_lock(str(root / "admission.lock")) as allowed:
            events["admission_results"].append(allowed)
        print(json.dumps(events)); return
    if mode != "native":
        raise AssertionError("Unknown probe")
    original_connect, original_gate = sqlite3.connect, server.admission_lock
    def trace(sql):
        if sql.lstrip().upper().startswith(("CREATE ", "INSERT ", "UPDATE ", "ALTER ", "DELETE ")):
            events["sql_writes"] += 1
    def connect(*args, **kwargs):
        cx = original_connect(*args, **kwargs)
        events["sqlite_connections"] += 1
        cx.set_trace_callback(trace)
        return cx
    @contextmanager
    def observed_gate(path):
        with original_gate(path) as admitted:
            events["admission_results"].append(admitted)
            yield admitted
    class ListenerBoundary(BaseException):
        pass
    def stop_before_listener(*args, **kwargs):
        events["listener_boundary"] = True
        raise ListenerBoundary()
    with patch.object(sqlite3, "connect", connect), patch.object(server, "admission_lock", observed_gate), \
         patch.object(server, "make_server", stop_before_listener), \
         patch.object(threading.Thread, "start", side_effect=AssertionError("No child workers")), \
         patch.object(sys, "argv", ["cutline.server", "--data", str(root / "data")]):
        try:
            server.main()
        except ListenerBoundary:
            pass
        else:
            raise AssertionError("Expected listener boundary was not reached")
    print(json.dumps(events))


class NativeCurrentLifecycleBoundaryTests(unittest.TestCase):
    def setUp(self):
        exact_sources()
        temp = tempfile.TemporaryDirectory(prefix="native-boundary-", dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "FIXTURE_ONLY").write_bytes(MARKER)
        (self.root / "admission.lock").touch(mode=0o600)
        self.host = helper()
        self.enterContext(patch.dict(os.environ, {
            "PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
            "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_PUBLIC_LIVE": "0",
            "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0", "CUTLINE_PUBLIC_SIGNUP": "0"}, clear=True))
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("No parent network")))
        self.enterContext(patch.object(self.host, "invoke", side_effect=AssertionError("No host commands")))
        self.enterContext(patch.object(self.host, "write_production_file", side_effect=AssertionError("No host writes")))

    def child(self, mode, existing=False):
        env = {"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
               "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_PUBLIC_LIVE": "0",
               "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0", "CUTLINE_PUBLIC_SIGNUP": "0",
               "CUTLINE_REQUIRE_EXISTING_DATA": str(int(existing)),
               "CUTLINE_ADMISSION_LOCK": str(self.root / "admission.lock"),
               # Deliberately unsupported hint, not a claim of a native policy interface.
               "CUTLINE_READER_AUTHORITY": str(self.root / "authority")}
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--probe", mode, str(self.root)],
                                cwd=ROOT, env=env, text=True, capture_output=True, timeout=12, check=True)
        return json.loads(result.stdout)

    def assert_native_gap(self, result):
        self.assertEqual(result["network_attempts"], 0)
        self.assertEqual(result["authority_reads"], 0)
        self.assertGreater(result["sqlite_connections"], 0)
        self.assertGreater(result["sql_writes"], 0)
        self.assertEqual(result["admission_results"], [False])
        self.assertTrue(result["listener_boundary"])

    def test_native_main_opens_new_store_without_authority_under_host_exclusion(self):
        self.assertFalse((self.root / "data").exists())
        with self.host.exclusive_admission(self.root / "admission.lock"):
            result = self.child("native")
        self.assert_native_gap(result)
        self.assertTrue((self.root / "data/studio.sqlite3").is_file())

    def test_data_only_restored_copy_is_opened_despite_unsupported_authority(self):
        from cutline.db import Store
        source = Store(self.root / "source")
        with source.tx() as cx:
            cx.execute("CREATE TABLE fixture_retained_receipt (value TEXT NOT NULL)")
            cx.execute("INSERT INTO fixture_retained_receipt VALUES ('accepted-fixture-not-a-provider-request')")
        shutil.copytree(source.root, self.root / "data")
        authority = self.root / "authority"; authority.mkdir()
        path = authority / "reader-floor.json"
        path.write_text(json.dumps({"schema_version": "cutline.reader-authority.v1", "authority_id": "a" * 32,
                                    "generation": 9, "required_contracts": ["cutline.execution.v2"]}))
        before = path.read_bytes()
        with self.host.exclusive_admission(self.root / "admission.lock"):
            result = self.child("native", existing=True)
        self.assert_native_gap(result)
        self.assertEqual(path.read_bytes(), before)
        with sqlite3.connect(f"file:{self.root / 'data/studio.sqlite3'}?mode=ro", uri=True) as cx:
            self.assertEqual(cx.execute("SELECT value FROM fixture_retained_receipt").fetchone()[0],
                             "accepted-fixture-not-a-provider-request")
        # This sentinel checks fixture preservation only, not real receipt recovery or acceptance.

    def test_real_child_shared_gate_denies_during_host_ex_and_accepts_after_release(self):
        with self.host.exclusive_admission(self.root / "admission.lock"):
            result = self.child("shared")
            self.assertEqual(result["admission_results"], [False])
            self.assertEqual(result["sqlite_connections"], 0)
        self.assertEqual(self.child("shared")["admission_results"], [True])
        self.assertFalse((self.root / "data").exists())

    def test_exact_host_switch_health_is_nested_under_ex_but_same_image_health_is_not(self):
        tree = ast.parse((ROOT / "deploy/node404/deploy-cutline").read_text())
        functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        def calls(node, name):
            return [n for n in ast.walk(node) if isinstance(n, ast.Call)
                    and ((isinstance(n.func, ast.Name) and n.func.id == name)
                         or (isinstance(n.func, ast.Attribute) and n.func.attr == name))]
        gates = [n for n in ast.walk(functions["deploy"]) if isinstance(n, ast.With)
                 and any(isinstance(i.context_expr, ast.Call) and isinstance(i.context_expr.func, ast.Name)
                         and i.context_expr.func.id == "exclusive_admission" for i in n.items)]
        self.assertEqual(len(gates), 2)
        switch = calls(functions["deploy"], "switch")
        self.assertEqual(len(switch), 1)
        self.assertTrue(any(switch[0] in list(ast.walk(gate)) for gate in gates))
        self.assertEqual(len(calls(functions["switch"], "verify")), 2)  # incoming and compatible fallback
        self.assertEqual(len(calls(functions["switch"], "flock")), 0)
        self.assertEqual(len(calls(functions["deploy"], "verify")), 2)  # same-image paid-off / normal
        self.assertTrue(all(not calls(gate, "verify") for gate in gates))
        # Structural location evidence, not execution of deploy(), switch() or a container.

    def test_transport_patch_does_not_change_any_module_body_outside_wsgi_and_reader_import(self):
        # Verify the candidate scope, not just the previously observed gap.
        prior = ROOT / "tests/fixtures/native_predecessor_08938497/cutline/server.py"
        self.assertEqual(hashlib.sha256(prior.read_bytes()).hexdigest(),
                         "e70e000b0d4a3ab3c7d07454f0bd6519cd207250901116de202649677c62e7a0")
        def before_restore(path):
            # #76 adds one exact pre-Store guard. Reconstruct and verify
            # the unchanged #72 source, not an allowlist of AST exceptions.
            raw = path.read_bytes()
            if path == ROOT / "cutline/server.py":
                guard = (b"    from .restore_gate import HOLD, restore_held\n"
                         b"    if restore_held(options.data):\n        p.error(HOLD)\n")
                self.assertEqual(raw.count(guard), 1)
                self.assertLess(raw.index(guard), raw.index(b"db = Store(options.data"))
                raw = raw.replace(guard, b"")
                archived = checked_retained_server(ROOT).read_bytes()
                self.assertEqual(archived.count(guard), 1)
                self.assertLess(archived.index(guard), archived.index(b"db = Store(options.data"))
                # The exact #72 reconstruction is from untouched archive
                # bytes. The checks below still compare actual candidate AST.
                self.assertEqual(hashlib.sha256(archived.replace(guard, b"")).hexdigest(),
                                 "bc8a446137c65f386fe401aaceff438d18733cbfaee87bd18d93f85c387450f3")
            return ast.parse(raw)
        def protected(path):
            tree = before_restore(path)
            tree.body = [node for node in tree.body if not
                (isinstance(node, ast.ImportFrom) and node.level == 1 and node.module == "v3.api")]
            studio, = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Studio"]
            matched = [node for node in studio.body if isinstance(node, ast.FunctionDef) and node.name == "_dispatch"]
            self.assertEqual(len(matched), 1)
            studio.body.remove(matched[0])
            return ast.dump(tree, include_attributes=False)
        self.assertEqual(protected(prior), protected(ROOT / "cutline/server.py"))
        # Unlike the older transport change, #72 changes no imports outside _dispatch.
        before = ROOT / "tests/fixtures/native_predecessor_b7dcab67/cutline/server.py"
        self.assertEqual(hashlib.sha256(before.read_bytes()).hexdigest(),
                         "233f4748361c2d037bc0317d5bae48be334d686c0873622955d974404ac8100e")
        def outside_dispatch(path):
            tree = before_restore(path)
            studio, = [n for n in tree.body if isinstance(n,ast.ClassDef) and n.name == "Studio"]
            handler, = [n for n in studio.body if isinstance(n,ast.FunctionDef) and n.name == "_dispatch"]
            studio.body.remove(handler)
            return ast.dump(tree,include_attributes=False)
        self.assertEqual(outside_dispatch(before),outside_dispatch(ROOT / "cutline/server.py"))

    def test_exact_native_main_constructs_store_before_gate_and_ignores_gate_result(self):
        tree = ast.parse((ROOT / "cutline/server.py").read_text())
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        store = [n for n in ast.walk(main) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "Store"]
        gate = [n for n in ast.walk(main) if isinstance(n, ast.With)
                and any(isinstance(i.context_expr, ast.Call) and isinstance(i.context_expr.func, ast.Name)
                        and i.context_expr.func.id == "admission_lock" for i in n.items)]
        self.assertEqual(len(store), 1); self.assertEqual(len(gate), 1)
        self.assertLess(store[0].lineno, gate[0].lineno)
        self.assertIsNone(gate[0].items[0].optional_vars)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--probe":
        probe(sys.argv[2], sys.argv[3])
    else:
        unittest.main()

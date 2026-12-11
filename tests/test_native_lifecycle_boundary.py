"""Run the original five native negative witnesses on their original application.

These public test IDs are intentionally preserved. The predecessor is ordinary
files in a temporary standalone tree: no current Cutline import, Git, network,
provider, live data, cross-branch module alias or historical pin exception.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile

from historical_director_policy import retained_source
import unittest

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "tests/fixtures/native_predecessor_08938497"
MANIFEST_SHA256 = "db4cf72e9fa51a025cc063722d23cd0aa8ffaef93a18984f49ef922c1bde9bb6"


def _relative(value):
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in value.split("/")):
        raise AssertionError("Invalid predecessor evidence location")
    return Path(*path.parts)


def _materialize(destination):
    manifest_bytes = (EVIDENCE / "manifest.json").read_bytes()
    if hashlib.sha256(manifest_bytes).hexdigest() != MANIFEST_SHA256:
        raise AssertionError("Historical native source inventory has changed")
    manifest = json.loads(manifest_bytes)
    if (manifest["source_commit"] != "08938497bc7b65f16fb3dd2d6ff9772edd3669b0"
            or manifest["source_tree"] != "5bca78046817f56c382c52f7587d3f92dba968d5"):
        raise AssertionError("Unknown native predecessor")
    for name, proof in manifest["records"].items():
        output = destination / _relative(name)
        source = retained_source(ROOT, _relative(proof["source"]).as_posix(), proof["sha256"])
        if source.resolve() != source or not source.is_file():
            raise AssertionError("Missing regular local predecessor source: " + name)
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != proof["sha256"]:
            raise AssertionError("Preserve the original immutable source before changing: " + name)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as handle:
            handle.write(data)


class NativeLifecycleBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory(prefix="cutline-historical-native-")
        cls.addClassCleanup(cls.scratch.cleanup)
        cls.root = Path(cls.scratch.name)
        _materialize(cls.root)

    def _original(self):
        selector = "NativeLifecycleBoundaryTests." + self._testMethodName
        test = self.root / "tests/test_native_lifecycle_boundary.py"
        result = subprocess.run([sys.executable, "-I", "-B", str(test), selector, "-v"],
            cwd=self.root, env={"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True, text=True, timeout=45, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stderr, r"Ran 1 test in [\d.]+s\s+OK\s*$")

    def test_native_main_opens_new_store_without_authority_under_host_exclusion(self):
        self._original()

    def test_data_only_restored_copy_is_opened_despite_unsupported_authority(self):
        self._original()

    def test_real_child_shared_gate_denies_during_host_ex_and_accepts_after_release(self):
        self._original()

    def test_exact_host_switch_health_is_nested_under_ex_but_same_image_health_is_not(self):
        self._original()

    def test_exact_native_main_constructs_store_before_gate_and_ignores_gate_result(self):
        self._original()

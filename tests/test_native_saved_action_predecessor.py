"""Replay the unmodified b7dcab67 witness against its exact original source inventory."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from historical_director_policy import retained_source
import unittest

from test_native_lifecycle_boundary import ROOT, _relative

class PreviousDevelopmentNativeSource(unittest.TestCase):
    def test_exact_pre_saved_action_development_witness(self):
        raw = (ROOT / "tests/fixtures/native_predecessor_b7dcab67/manifest.json").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), "1d5f55212ceeaaa293b5cbbd3c8f6968307ec1fe8eb176a9e9b14b3f0388091f")
        inventory = json.loads(raw)
        self.assertEqual(inventory["source_commit"], "b7dcab67364a66d8756b1582758eef483c76d827")
        self.assertEqual(inventory["source_tree"], "7383932ce24c4455d8cfda59f23ddf2f51c9f449")
        with tempfile.TemporaryDirectory() as folder:
            tree = Path(folder)
            for name, proof in inventory["records"].items():
                source = retained_source(ROOT, _relative(proof["source"]).as_posix(), proof["sha256"])
                self.assertEqual(source.resolve(), source)
                data = source.read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), proof["sha256"], name)
                target = tree / _relative(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as f:
                    f.write(data)
            result = subprocess.run([sys.executable,"-I","-B","tests/test_native_current_lifecycle_boundary.py","-v"],
                cwd=tree,env={"PATH":os.defpath,"LANG":"C.UTF-8"},capture_output=True,text=True,timeout=60)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertRegex(result.stderr,r"Ran 6 tests in [\d.]+s\s+OK\s*$")

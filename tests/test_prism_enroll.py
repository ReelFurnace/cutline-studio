"""Public bootstrap CLI, disposable proof-of-possession identities only."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


SCRIPT = Path(__file__).resolve().parents[1] / "operators/prism_enroll.py"


class Bootstrap(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.pins = []
        self.keys = {}
        for role in ("owner", "reviewer"):
            self.keys[role] = key = Ed25519PrivateKey.generate()
            raw = key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
            self.pins.append(sha256(raw).hexdigest())
            self.write(role + ".der", raw)

    def write(self, name, value):
        path = self.root / name
        path.write_bytes(value)
        path.chmod(0o600)

    def invoke(self, mode, success=False):
        result = subprocess.run([sys.executable, "-I", "-B", "-S", str(SCRIPT), mode, *self.pins],
                                cwd=self.root, env={}, capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stderr), (0 if success else 1, b""))
        if not success:
            self.assertIn(b"refused", result.stdout)
        self.assertFalse((self.root / "launch.json").exists())

    def proof(self):
        self.invoke("prepare", success=True)
        for role, key in self.keys.items():
            raw = (self.root / (role + ".json")).read_bytes()
            self.assertEqual(json.loads(raw)["action"], "prove-key-only:no-spend:no-send")
            self.write(role + ".sig", key.sign(raw))

    def test_once_no_authority(self):
        self.proof()
        self.invoke("verify", success=True)
        output = json.loads((self.root / "pins.json").read_bytes())
        self.assertEqual(output["keys"], {r: k.public_key().public_bytes_raw().hex() for r, k in self.keys.items()})
        self.invoke("verify")
        self.invoke("prepare")

    def test_previous_ceremony_and_swapped_role_refused(self):
        self.proof()
        self.write("owner.sig", (self.root / "reviewer.sig").read_bytes())
        self.invoke("verify")
        self.write("owner.sig", self.keys["owner"].sign((self.root / "owner.json").read_bytes()))
        self.write("challenge", sha256(b"another").hexdigest().encode())
        self.invoke("verify")
        self.assertFalse((self.root / "pins.json").exists())

    def test_pinned_out_of_band_and_two_distinct_roles(self):
        self.pins.reverse()
        self.invoke("prepare")
        self.pins[1] = self.pins[0]
        self.write("owner.der", (self.root / "reviewer.der").read_bytes())
        self.invoke("prepare")
        self.assertFalse((self.root / "challenge").exists())

"""Test an isolated installed pair of CLIs end to end without any network or real enrollment."""
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cutline.db import Store
from cutline.provider_settings import DEFAULT_MODELS
from cutline.v3.costing import canonical
from cutline.v3.director_sender import _review_bytes

# This harness is never installed. Replace only the HTTPS boundary in the isolated process.
_FAKE = """
import io, runpy, sys, urllib.request, urllib.response
from email.message import Message
from hashlib import sha256
from pathlib import Path
def deny(event, args):
    if event.startswith('socket.'):
        raise RuntimeError('no network')
sys.addaudithook(deny)
def fake(self, req):
    if (req.get_method() != 'POST' or req.full_url != 'https://generativelanguage.googleapis.com/v1beta/interactions'
        or req.get_header('X-goog-api-key') not in {'synthetic_offline_key_only','AQ.synthetic_offline_key_only'}
        or sha256(req.data).hexdigest() != '481909f1014f99777453314738b09f0a4a9bf3589856a0f4ff2e0395f3839b4a'):
        raise AssertionError()
    with open('observations','ab') as f:
        f.write(b'1')
    body=b'{"dummy":true}'
    headers=Message()
    headers['Content-Type']='application/json'
    headers['Content-Length']=str(len(body))
    result=urllib.response.addinfourl(io.BytesIO(body),headers,req.full_url,200)
    result.msg='synthetic'
    return result
urllib.request.HTTPSHandler.https_open=fake
runpy.run_path('../host/runtime/tools/private_prism_launch.py', run_name='__main__')
"""


def private(path, data):
    path.write_bytes(data if isinstance(data, bytes) else canonical(data).encode())
    path.chmod(0o600)


def invoke(root, script, fake=False):
    args = ["-c", _FAKE] if fake else [str(script)]
    out = subprocess.run([sys.executable, "-I", "-B", "-S", *args], env={}, cwd=root,
                         capture_output=True, timeout=25)
    if out.stderr:
        raise AssertionError("private stderr must stay empty")
    return out.returncode, out.stdout.decode().strip()


class PrivateLaunch(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        root = self.root = base / "isolated"
        home = base / "host"
        runtime = home / "runtime"
        active = self.active = home / "authority"
        en = home / "enrollment"
        controls = self.controls = root / "controls"
        settings, receipt = base / "settings", base / "receipt"
        for folder in (home, runtime, en, active, root, controls, settings, receipt):
            folder.mkdir(mode=0o700)
        for section in ("cutline", "tools", "tests/fixtures/v3_director"):
            shutil.copytree(Path(__file__).resolve().parents[1] / section, runtime / section,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
        self.script = runtime / "tools/private_prism_launch.py"
        spec = importlib.util.spec_from_file_location("fixture_host", self.script)
        operator = importlib.util.module_from_spec(spec)
        # CI imports this copy without -B. Do not let the fixture loader
        # write fresh bytecode into the immutable installation under test.
        with patch.object(sys, "dont_write_bytecode", True):
            spec.loader.exec_module(operator)
        private(controls / "epoch", b"f"*64)
        private(controls / "admission.lock", b"")
        self.receipt = receipt / "receipt.aes"
        private(self.receipt, b"x"*32)
        secret = Fernet.generate_key()
        private(settings / "settings.fernet", secret)
        sealed = Fernet(secret).encrypt(b"synthetic_offline_key_only")
        store = self.store = Store(root / "workspace", allow_legacy_key=False)
        with store.tx() as cx:
            cx.execute("INSERT INTO cutline_provider_versions(id,ciphertext) VALUES ('v1',?)", (sealed.decode(),))
            cx.execute("INSERT INTO cutline_provider_settings VALUES (1,1,'v1',?)", (json.dumps(DEFAULT_MODELS),))
        code, out = invoke(root, runtime / "tools/private_prism_prepare.py")
        if len(Path("/proc/net/dev").read_text().splitlines()) == 3:
            self.assertEqual(code, 0, out)
            job, instance = out.splitlines()[-1].split()
        else:
            # CI often lacks user namespaces. The actual prep CLI must refuse here.
            # Exercise its journal-only function on our inert fixture instead.
            self.assertEqual(code, 1)
            from tools import private_prism_prepare
            with patch.dict(sys.modules, {"private_prism_launch": operator}):
                job, instance = private_prism_prepare.initialize(root)
        reviewer, owner = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
        config = dict(settings_sha256=sha256(secret).hexdigest(), receipt_sha256=sha256(b"x"*32).hexdigest(),
                      candidate="a"*40, tree="b"*40, runtime=operator.bundle(),
                      instance=instance, workspace=str(store.root), controls=str(controls),
                      settings=str(settings), receipt=str(receipt),
                      reviewer=reviewer.public_key().public_bytes_raw().hex(),
                      owner=owner.public_key().public_bytes_raw().hex())
        private(en / "host.json", config)
        now = int(time.time())
        # All terms fictional. Only valid for this disposable instance and launch.
        offer = dict(job=job, project="offline-only", version="v1", nonce="c"*64, issued=now,
                     expires=now+120, terms_sha256="d"*64, invoice_max_microusd=205001,
                     approved_cents=21, project_available_cents=21)
        private(active / "offer.json", offer)
        pin, _, request, approval = operator.reconstruct(config, offer)
        self.pin = pin
        deadline = time.monotonic_ns() + 30_000_000_000
        private(active / "launch.json", dict(approval=approval.fingerprint, nonce=offer["nonce"],
                                              request=approval.quote.request_digest, deadline_ns=deadline))
        review = _review_bytes(pin, approval, request, sha256(sealed).hexdigest(), deadline)
        account = canonical(dict(schema="cutline.director.qualified-account.v1",
                                 basis="enrolled-project:all-in-USD-including-tax:isolated-host",
                                 review_sha256=sha256(review).hexdigest(),
                                 invoice_max_microusd=205001, project_available_cents=21)).encode()
        self.intent = canonical(dict(schema="cutline.director.send-once.v1",
                                     qualified_account_sha256=sha256(account).hexdigest(),
                                     launch_sha256=sha256(pin.binding()).hexdigest(),
                                     action="one-text-post:no-retries", approved_usd_cents=21)).encode()
        self.proof = dict(review=reviewer.sign(review).hex(), account=reviewer.sign(account).hex(),
                          owner=owner.sign(self.intent).hex())
        private(active / "proof.json", self.proof)

    def test_isolated_prepare_reserve_and_quarantine_once(self):
        self.assertEqual(invoke(self.root, self.script, fake=True), (0, "receipt-held"))
        self.assertEqual(invoke(self.root, self.script, fake=True), (1, "refused"))
        self.assertEqual((self.root / "observations").read_bytes(), b"1")
        with self.store.tx(False) as cx:
            self.assertEqual([tuple(row) for row in cx.execute(
                "SELECT state,disposition,ceiling FROM v3_spend_reservations")], [("uncertain","reserved",21)])
            self.assertEqual([x[0] for x in cx.execute("SELECT action FROM v3_spend_events ORDER BY id")],
                             ["reserve", "director_bound", "dispatch", "director_opening", "uncertain"])
        packet = (self.controls / ("sender-reply-" + self.pin.nonce_sha256)).read_bytes()
        aad = self.pin.binding() + b"\n" + self.intent + b"\nquarantine-http-200-json"
        self.assertEqual(AESGCM(b"x"*32).decrypt(packet[:12], packet[12:], aad), b'{"dummy":true}')

    def test_vault_changed_before_admission(self):
        private(self.receipt, b"y"*32)
        self.assertEqual(invoke(self.root, self.script, fake=True), (1, "held"))
        self.assertFalse((self.root / "observations").exists())
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM v3_spend_reservations").fetchone()[0], 0)

    def test_disabled_or_unsigned_no_reservation(self):
        private(self.active / "REVOKED", b"disabled")
        self.assertEqual(invoke(self.root, self.script, fake=True), (1, "refused"))
        self.assertEqual(len(list(self.controls.iterdir())), 2)
        (self.active / "REVOKED").unlink()  # fixture-only, no launch attempted yet
        private(self.active / "proof.json", {**self.proof, "owner": self.proof["review"]})
        self.assertEqual(invoke(self.root, self.script, fake=True), (1, "held"))
        self.assertFalse((self.root / "observations").exists())
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM v3_spend_reservations").fetchone()[0], 0)

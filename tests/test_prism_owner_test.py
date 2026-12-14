"""Rehearse the uninstalled alternative with fake keys and a socket-denied opener."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cutline.v3.costing import canonical
import test_private_prism_launch as fixture


class OwnerTest(unittest.TestCase):
    def setUp(self):
        fixture.PrivateLaunch.setUp(self)
        self.home = self.root.parent / "host"
        orig_enroll = self.home / "enrollment"
        self.enroll = self.home / "owner-test-enrollment"
        self.auth = self.home / "owner-test-authority"
        self.enroll.mkdir(0o700)
        self.auth.mkdir(0o700)
        self.operator = self.home / "runtime/operators/prism_owner_test.py"
        self.operator.parent.mkdir(0o700)
        shutil.copyfile(Path(__file__).resolve().parents[1] / "operators/prism_owner_test.py", self.operator)
        self.owner = Ed25519PrivateKey.generate()
        self.host = json.loads((orig_enroll / "host.json").read_text())
        del self.host["reviewer"]
        self.host["owner"] = self.owner.public_key().public_bytes_raw().hex()
        self.host["operator"] = sha256(self.operator.read_bytes()).hexdigest()
        fixture.private(self.enroll / "host.json", self.host)
        self.offer = json.loads((self.active / "offer.json").read_text())
        self.terms = canonical({"basis": "synthetic test only"}).encode("ascii")
        self.offer["terms_sha256"] = sha256(self.terms).hexdigest()
        fixture.private(self.auth / "verified-terms.json", self.terms)
        fixture.private(self.auth / "offer.json", self.offer)
        fixture.private(self.auth / "window.json", {"deadline_ns":time.monotonic_ns()+50_000_000_000})

    def invoke(self, mode):
        if mode == "describe":
            arg=[str(self.operator),mode]
        else:
            before=fixture._FAKE[:fixture._FAKE.index("runpy.run_path")]
            arg=["-c", before + """
m=runpy.run_path('../host/runtime/operators/prism_owner_test.py',run_name='fixture_owner')
m['main'].__globals__['route_check']=lambda: None
sys.argv=['fixture_owner','send']
m['runtime_init']()
try:
    result=m['main']()
except Exception:
    result='refused'
print(result)
sys.exit(0 if result=='receipt-held' else 1)
"""]
        p=subprocess.run([sys.executable,"-I","-B","-S",*arg],cwd=self.root,env={},
                         capture_output=True,timeout=30)
        self.assertEqual(p.stderr,b"")
        return p.returncode,p.stdout

    def sign(self):
        status, challenge=self.invoke("describe")
        self.assertEqual(status,0,challenge)
        signed=json.loads(challenge)
        self.assertEqual(signed["schema"],"cutline.director.owner-only-supervised-s1.v1")
        self.assertEqual(signed["request_limit"],1)
        fixture.private(self.auth / "approval.json",{"signature":self.owner.sign(challenge).hex()})
        return challenge

    def states(self):
        with self.store.tx(False) as cx:
            return [tuple(r) for r in cx.execute(
                "SELECT state,disposition,ceiling FROM v3_spend_reservations")]

    def test_one_post_ledger_and_quarantine_no_retry(self):
        self.sign()
        self.assertEqual(self.states(),[])
        self.assertEqual(self.invoke("send"),(0,b"receipt-held\n"))
        self.assertEqual(self.invoke("send"),(1,b"refused\n"))
        self.assertEqual((self.root/"observations").read_bytes(),b"1")
        self.assertEqual(self.states(),[("uncertain","reserved",21)])
        receipt=self.controls/("owner-test-reply-"+self.offer["nonce"])
        intent=(self.controls/("owner-test-intent-"+self.offer["nonce"])).read_bytes()
        binding=(self.controls/("nonce-"+self.offer["nonce"])).read_bytes()
        packet=receipt.read_bytes()
        self.assertEqual(AESGCM(b"x"*32).decrypt(packet[:12],packet[12:],binding+b"\n"+intent+
                        b"\nowner-test-quarantine-http-200-json"),b'{"dummy":true}')

    def test_scope_changed_after_signature_never_opens(self):
        self.sign()
        fixture.private(self.auth / "offer.json",{**self.offer,"project":"wrong-project"})
        self.assertNotEqual(self.invoke("send")[0],0)
        self.assertFalse((self.root/"observations").exists())
        self.assertEqual(self.states(),[])

    def test_revocation_before_launch_does_not_consume_slots(self):
        self.sign()
        fixture.private(self.auth / "REVOKED",b"stopped")
        self.assertEqual(self.invoke("send"),(1,b"refused\n"))
        self.assertEqual(len(list(self.controls.iterdir())),2)
        self.assertEqual(self.states(),[])

    def test_over_fixed_cap_cannot_be_described_or_sent(self):
        fixture.private(self.auth / "offer.json",{**self.offer,"invoice_max_microusd":1000001,
                                                  "approved_cents":101,"project_available_cents":101})
        self.assertEqual(self.invoke("describe"),(1,b"refused\n"))
        self.assertEqual(self.invoke("send"),(1,b"refused\n"))
        self.assertEqual(self.states(),[])

    def test_wrong_owner_signature_has_no_reservation(self):
        challenge=self.sign()
        fake_signer=Ed25519PrivateKey.generate()
        fixture.private(self.auth / "approval.json",{"signature":fake_signer.sign(challenge).hex()})
        self.assertNotEqual(self.invoke("send")[0],0)
        self.assertFalse((self.root/"observations").exists())
        self.assertEqual(self.states(),[])

    def test_expired_original_grant_has_no_reservation(self):
        self.sign()
        fixture.private(self.auth / "window.json",{"deadline_ns":time.monotonic_ns()-1})
        self.assertEqual(self.invoke("send"),(1,b"refused\n"))
        self.assertFalse((self.root/"observations").exists())
        self.assertEqual(self.states(),[])

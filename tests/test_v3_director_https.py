"""Exercise the actual isolated one-shot entrypoint, never a provider."""
import os
import sys
import unittest

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cutline.v3.director_https import send_once
from cutline.v3.director_runner import LaunchPin
from director_https_fixture import FAKE_KEY, REPLY, SETTINGS_KEY
import test_v3_director_runner as operator


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux operator contract")
class IsolatedHTTPSTests(unittest.TestCase):
    count = operator.PrivateRunnerTests.count
    invoke = operator.PrivateRunnerTests.invoke

    def setUp(self):
        operator.PrivateRunnerTests.setUp(self)
        self.launch = LaunchPin(self.case.legacy.root, self.controls, *self.pin)
        self.intent = self.controls / ("sender-intent-" + self.pin[2])
        self.reply = self.controls / ("sender-reply-" + self.pin[2])
        sealed = Fernet(SETTINGS_KEY).encrypt(FAKE_KEY).decode("ascii")
        with self.case.legacy.tx() as cx:
            cx.execute("UPDATE cutline_provider_versions SET ciphertext=? WHERE id='version-test'", (sealed,))

    def exercise(self, scenario, *, result="held", peers=1, limit=9):
        self.assertEqual(self.invoke("https-" + scenario, limit=limit), result)
        self.assertEqual((self.count("peer"), self.count("checked-peer")), (peers, peers))
        self.assertEqual(self.count("network-attempt"), 0)
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.invoke("https-normal", limit=9), "refused")
        self.assertEqual(self.invoke(recover=True), "held")
        self.assertEqual(self.count("peer"), peers)
        self.assertEqual(self.count("resolved"), 0)
        self.assertEqual(self.count("checked"), 0)
        for path in self.controls.iterdir():
            self.assertNotIn(FAKE_KEY, path.read_bytes())
            self.assertNotIn(REPLY, path.read_bytes())

    def held(self):
        row = self.case.inspect("uncertain", ["dispatch", "director_opening", "uncertain"])
        self.assertIsNone(row["audit"][-1]["evidence_ref"])
        with self.case.legacy.tx(False) as cx:
            self.assertIsNone(self.case.ledger._row(cx, self.case.attempt)["receipt_ref"])
        self.assertIsNone(row["billing_at"])

    def test_one_sealed_post_quarantined_with_exact_binding_not_accepted(self):
        self.exercise("normal", result="receipt-held")
        self.held()
        self.assertEqual(self.reply.stat().st_mode & 0o777, 0o600)
        packet = self.reply.read_bytes()
        aad = self.launch.binding() + b"\n" + self.intent.read_bytes() + b"\nquarantine-http-200-json"
        cipher = AESGCM(b"1"*32)
        self.assertEqual(cipher.decrypt(packet[:12], packet[12:], aad), REPLY)
        with self.assertRaises(InvalidTag):
            cipher.decrypt(packet[:12], packet[12:], aad + b"!")
        with self.assertRaises(InvalidTag):
            cipher.decrypt(packet[:12], packet[12:-1] + bytes([packet[-1] ^ 1]), aad)

    def test_unconfigured_refuses_before_launch(self):
        self.assertEqual(send_once(self.launch), "refused")
        self.assertCountEqual([p.name for p in self.controls.iterdir()], ["admission.lock", "epoch"])

    def test_dirty_environment_or_unqualified_host_never_launches(self):
        self.assertEqual(self.invoke("https-normal", limit=9, env={"HTTPS_PROXY": "invalid"}), "refused")
        self.assertEqual(self.invoke("https-unqualified", limit=9), "refused")
        self.assertFalse(self.intent.exists())
        self.assertEqual(self.count("peer"), 0)
        self.case.inspect("prepared", [])

    def test_revoke_after_intent_cannot_open(self):
        self.exercise("revoke", peers=0)
        self.assertTrue(self.intent.exists())
        self.held()

    def test_hard_timeout_reaps_sender_preserves_hold(self):
        self.exercise("timeout", result="deadline", limit=3)
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.root / "child").read_text()), 0)
        self.held()


def refusal(scenario):
    def test(self):
        self.exercise(scenario, peers=0)
        self.assertFalse(self.intent.exists() or self.reply.exists())
        self.case.inspect("prepared", ["director_invalidated"])
    return test


def uncertain(scenario):
    def test(self):
        self.exercise(scenario, peers=int(scenario != "postintent"))
        self.assertTrue(self.intent.exists())
        self.assertEqual(self.reply.exists(), scenario == "postcustody")
        self.held()
    return test


for scenario in ("wrong-invoice", "insufficient", "other-project", "review-only", "owner-only", "bad-seal", "wrong-vault"):
    setattr(IsolatedHTTPSTests, "test_refuse_" + scenario.replace("-", "_"), refusal(scenario))
for scenario in ("error", "lost", "partial", "redirect", "postcustody", "postintent"):
    setattr(IsolatedHTTPSTests, "test_uncertain_" + scenario, uncertain(scenario))

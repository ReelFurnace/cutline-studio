"""Rehearse the uninstalled alternative with fake keys and a socket-denied opener."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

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

    def invoke(self, mode, *, signature_drift=False):
        if mode.startswith("describe"):
            arg=[str(self.operator),mode]
        else:
            before=fixture._FAKE[:fixture._FAKE.index("runpy.run_path")]
            if signature_drift:
                before += """
from contextlib import contextmanager
# After a genuine parent preflight and lease, overwrite the detached signature.
# The child must reject the changed authority before doing a reservation or POST.
def break_signature(runner):
    stock = runner._lease
    @contextmanager
    def with_drift(*a):
        with stock(*a) as lease:
            path = Path('../host/owner-test-authority/approval.json')
            path.write_text('{"signature":"' + '0'*128 + '"}')
            yield lease
    runner._lease = with_drift
"""
            arg=["-c", "MODE = " + repr(mode) + "\n" + before + """
m=runpy.run_path('../host/runtime/operators/prism_owner_test.py',run_name='fixture_owner')
m['main'].__globals__['route_check']=lambda: None
sys.argv=['fixture_owner',MODE]
m['runtime_init']()
if 'break_signature' in globals():
    from cutline.v3 import director_runner
    break_signature(director_runner)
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

    def estimate_offer(self):
        location = self.home / "owner-test-estimate-authority"
        location.mkdir(0o700)
        evidence = canonical({"basis": "synthetic estimate, not invoice maximum"}).encode("ascii")
        offer = {k: v for k, v in self.offer.items() if k != "invoice_max_microusd"}
        offer.update(estimate_microusd=964240, approved_cents=100, project_available_cents=200,
                     risk_ack="One test POST; actual provider charge may exceed the estimate and local reserve.",
                     terms_sha256=sha256(evidence).hexdigest())
        fixture.private(location / "estimate-evidence.json", evidence)
        fixture.private(location / "offer.json", offer)
        fixture.private(location / "window.json", {"deadline_ns":time.monotonic_ns()+50_000_000_000})
        return location, offer

    def test_estimate_packet_is_explicit_and_standard_approval_cannot_authorize_it(self):
        controls = {p.name for p in self.controls.iterdir()}
        ordinary = self.sign()
        location, offer = self.estimate_offer()
        fixture.private(location / "approval.json", {"signature":self.owner.sign(ordinary).hex()})
        self.assertEqual(self.invoke("send-estimate"), (1,b"refused\n"))
        self.assert_no_launch(controls)
        status, packet = self.invoke("describe-estimate")
        self.assertEqual(status, 0, packet)
        decision = json.loads(packet)
        self.assertEqual(decision["schema"], "cutline.director.owner-only-estimate-exception.v1")
        self.assertEqual(decision["estimate_microusd"], 964240)
        self.assertEqual(decision["authorized_cents"], 100)
        self.assertEqual(decision["risk_ack"], offer["risk_ack"])
        self.assertIs(decision["invoice_max_verified"], False)
        self.assertNotIn("all_in_microusd", decision)
        fixture.private(location / "approval.json", {"signature":self.owner.sign(packet).hex()})
        self.assertEqual(self.invoke("send-estimate"), (0,b"receipt-held\n"))
        self.assertEqual(self.invoke("send-estimate"), (1,b"refused\n"))
        self.assertEqual(self.invoke("send"), (1,b"refused\n"))
        self.assertEqual((self.root / "observations").read_bytes(), b"1")
        self.assertEqual(self.states(), [("uncertain","reserved",100)])

    def test_estimate_requires_exact_risk_ack_and_full_local_reserve(self):
        controls = {p.name for p in self.controls.iterdir()}
        location, offer = self.estimate_offer()
        for values in ({"risk_ack":"yes"}, {"approved_cents":97}, {"estimate_microusd":1000001},
                       {"project_available_cents":99}, {"invoice_max_microusd":964240}):
            with self.subTest(values=values):
                fixture.private(location / "offer.json", {**offer, **values})
                self.assertEqual(self.invoke("describe-estimate"), (1,b"refused\n"))
                self.assertEqual(self.invoke("send-estimate"), (1,b"refused\n"))
                self.assert_no_launch(controls)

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

    def assert_no_launch(self, controls):
        self.assertEqual({p.name for p in self.controls.iterdir()}, controls)
        self.assertFalse((self.root / "observations").exists())
        self.assertEqual(self.states(), [])

    def test_scope_changed_after_signature_never_opens(self):
        controls = {p.name for p in self.controls.iterdir()}
        self.sign()
        fixture.private(self.auth / "offer.json",{**self.offer,"project":"wrong-project"})
        self.assertNotEqual(self.invoke("send")[0], 0)
        self.assert_no_launch(controls)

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

    def test_unsigned_bad_signature_preserve_slot_for_valid_signature(self):
        controls = {p.name for p in self.controls.iterdir()}
        status, challenge = self.invoke("describe")
        self.assertEqual(status, 0, challenge)
        self.assertEqual(self.invoke("send"), (1, b"refused\n"))
        self.assert_no_launch(controls)
        signature = self.owner.sign(challenge).hex()
        fake_signer = Ed25519PrivateKey.generate()
        for invalid in ("not-hex", fake_signer.sign(challenge).hex()):
            with self.subTest(length=len(invalid)):
                fixture.private(self.auth / "approval.json", {"signature": invalid})
                self.assertEqual(self.invoke("send"), (1, b"refused\n"))
                self.assert_no_launch(controls)
        fixture.private(self.auth / "approval.json", {"signature": signature})
        self.assertEqual(self.invoke("send"), (0, b"receipt-held\n"))
        self.assertEqual((self.root / "observations").read_bytes(), b"1")
        self.assertEqual(self.states(), [("uncertain", "reserved", 21)])

    def test_expired_original_grant_does_not_consume_slot(self):
        controls = {p.name for p in self.controls.iterdir()}
        self.sign()
        fixture.private(self.auth / "window.json", {"deadline_ns": time.monotonic_ns() - 1})
        self.assertEqual(self.invoke("send"), (1, b"refused\n"))
        self.assert_no_launch(controls)

    def workspace_data(self):
        with self.store.tx(False) as cx:
            return list(cx.iterdump())

    def test_policy_drift_is_refused_before_signature_or_launch_slot(self):
        import importlib.util

        self.estimate_offer()
        self.assertEqual(self.invoke("describe")[0], 0)
        self.assertEqual(self.invoke("describe-estimate")[0], 0)
        controls_before = {p.name for p in self.controls.iterdir()}
        runtime = self.home / "runtime"
        # A new reviewed runtime can change a policy implementation byte
        # without changing the saved model wire. Preserve the old draft.
        policy = runtime / "cutline/v3/director_journal.py"
        with policy.open("ab") as f:
            f.write(b"\n# represent a new reviewed policy build\n")
        launcher_path = runtime / "tools/private_prism_launch.py"
        spec = importlib.util.spec_from_file_location("new_fixture_host", launcher_path)
        launcher = importlib.util.module_from_spec(spec)
        with patch.object(sys, "dont_write_bytecode", True):
            spec.loader.exec_module(launcher)
        self.host["runtime"] = launcher.bundle()
        fixture.private(self.enroll / "host.json", self.host)

        for mode in ("describe", "describe-estimate", "send", "send-estimate"):
            with self.subTest(mode=mode):
                self.assertEqual(self.invoke(mode), (1, b"refused\n"))
                self.assert_no_launch(controls_before)

    def test_describe_is_read_only_with_existing_schema(self):
        controls = {p.name for p in self.controls.iterdir()}
        before = self.workspace_data()
        existing = self.store.db.read_bytes()
        self.assertEqual(self.invoke("describe")[0], 0)
        self.assertEqual(self.workspace_data(), before)
        self.assertEqual(self.store.db.read_bytes(), existing)
        self.assert_no_launch(controls)

    def test_describe_refuses_missing_director_schema_without_repair(self):
        controls = {p.name for p in self.controls.iterdir()}
        from cutline.v3.director_journal import _TABLES, _schema_objects
        with self.store.tx() as cx:
            # Remove the entire journal, not just one table: an ordinary
            # DirectorJournal constructor would now install fresh history.
            for name in reversed(_TABLES):
                cx.execute(f'DROP TABLE "{name}"')
            self.assertEqual(_schema_objects(cx), {})
        before = self.workspace_data()
        existing = self.store.db.read_bytes()
        self.assertEqual(self.invoke("describe"), (1, b"refused\n"))
        self.assertEqual(self.workspace_data(), before)
        self.assertEqual(self.store.db.read_bytes(), existing)
        self.assert_no_launch(controls)

    def test_child_rejects_signature_changed_after_preflight_and_lease(self):
        controls = {p.name for p in self.controls.iterdir()}
        self.sign()
        self.assertEqual(self.invoke("send", signature_drift=True), (1, b"held\n"))
        self.assertFalse((self.root / "observations").exists())
        self.assertEqual(self.states(), [])
        self.assertEqual({p.name.split("-")[0] for p in self.controls.iterdir() if p.name not in controls},
                         {"nonce", "request"})

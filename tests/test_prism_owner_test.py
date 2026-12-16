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

    def invoke(self, mode, *, signature_drift=False, reply_behavior=None, http_fixture=None):
        if mode.startswith("describe"):
            arg=[str(self.operator),mode]
        else:
            before=fixture._FAKE[:fixture._FAKE.index("runpy.run_path")]
            if http_fixture is not None:
                before += "REPLY=" + repr(http_fixture) + "\n" + """
import http.client
stock_fake = urllib.request.HTTPSHandler.https_open
class MemoryInput:
    def makefile(self, mode):
        return io.BytesIO(REPLY)
def parsed(self, req):
    stock_fake(self, req).close()  # Exact request assertion and one opening.
    response = http.client.HTTPResponse(MemoryInput())
    response.begin()
    response.url = req.full_url
    response.msg = response.reason  # urllib's AbstractHTTPHandler.do_open shape.
    return response
urllib.request.HTTPSHandler.https_open = parsed
"""
            if reply_behavior:
                before += "BEHAVIOR=" + repr(reply_behavior) + "\n" + """
from urllib.error import HTTPError
stock_fake = urllib.request.HTTPSHandler.https_open
def reject(self, req):
    stock_fake(self, req).close()  # Checks exact payload and accounts for one opening.
    if BEHAVIOR == 'timeout':
        raise TimeoutError('private-transport-error-marker')
    body = b'private-error-body-marker AQ.synthetic_offline_key_only'
    headers = Message()
    headers['Content-Type'] = 'application/json'
    headers['Content-Length'] = str({
        'truncated': len(body)+1, 'oversized': 524289,
        'empty200': 0,
    }.get(BEHAVIOR, len(body)))
    if BEHAVIOR == 'invalid_headers':
        headers['Content-Length'] = str(len(body))
    if BEHAVIOR == 'empty200':
        result = urllib.response.addinfourl(io.BytesIO(b''),headers,req.full_url,200)
        result.msg = 'synthetic'
        return result
    raise HTTPError(req.full_url, 400, 'private-error-reason-marker', headers, io.BytesIO(body))
urllib.request.HTTPSHandler.https_open = reject
"""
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

    def test_google_authorization_key_reaches_exact_mock_once(self):
        from cryptography.fernet import Fernet
        location, _ = self.estimate_offer()
        keyfile = Path(self.host["settings"]) / "settings.fernet"
        sealed = Fernet(keyfile.read_bytes()).encrypt(b"AQ.synthetic_offline_key_only")
        with self.store.tx() as cx:
            cx.execute("UPDATE cutline_provider_versions SET ciphertext=? WHERE id='v1'", (sealed.decode(),))
        status, challenge = self.invoke("describe-estimate")
        self.assertEqual(status, 0)
        fixture.private(location / "approval.json", {"signature": self.owner.sign(challenge).hex()})
        self.assertEqual(self.invoke("send-estimate"), (0, b"receipt-held\n"))
        self.assertEqual(self.invoke("send-estimate"), (1, b"refused\n"))
        self.assertEqual((self.root / "observations").read_bytes(), b"1")
        self.assertEqual(self.states(), [("uncertain", "reserved", 100)])

    def test_legacy_settings_format_refused_before_local_reserve(self):
        from cryptography.fernet import Fernet
        location, _ = self.estimate_offer()
        keyfile = Path(self.host["settings"]) / "settings.fernet"
        # Older isolated Settings accepted a dot; stock transport never did.
        sealed = Fernet(keyfile.read_bytes()).encrypt(b"synthetic.legacy.key.only")
        with self.store.tx() as cx:
            cx.execute("UPDATE cutline_provider_versions SET ciphertext=? WHERE id='v1'", (sealed.decode(),))
        status, challenge = self.invoke("describe-estimate")
        self.assertEqual(status, 0)
        fixture.private(location / "approval.json", {"signature": self.owner.sign(challenge).hex()})
        self.assertEqual(self.invoke("send-estimate"), (1, b"held\n"))
        self.assertFalse((self.root / "observations").exists())
        self.assertEqual(self.states(), [])
        records = list(self.controls.glob("owner-test-local-refusal-*"))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].read_bytes(), b"CREDENTIAL_PREFLIGHT_REFUSED")
        self.assertEqual(self.invoke("send-estimate"), (1, b"refused\n"))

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

    def observed_failure(self, behavior, category, status, code=None, *, http_fixture=None):
        location, offer = self.estimate_offer()
        exit_code, packet = self.invoke("describe-estimate")
        self.assertEqual(exit_code, 0)
        fixture.private(location / "approval.json", {"signature": self.owner.sign(packet).hex()})
        fixture_args = {"reply_behavior": behavior, "http_fixture": http_fixture}
        self.assertEqual(self.invoke("send-estimate", **fixture_args), (1, b"held\n"))
        self.assertEqual(self.invoke("send-estimate", **fixture_args), (1, b"refused\n"))
        self.assertEqual((self.root / "observations").read_bytes(), b"1")
        self.assertEqual(self.states(), [("uncertain", "reserved", 100)])
        outcome = self.controls / ("owner-test-outcome-" + offer["nonce"])
        self.assertEqual(outcome.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(outcome.read_bytes()), {"category": category, "http_status": status,
                                                           "transport_code": code})
        self.assertEqual(list(self.controls.glob("owner-test-local-refusal-*")), [])
        self.assertEqual(list(self.controls.glob("owner-test-reply-*")), [])
        for file in self.controls.iterdir():
            data = file.read_bytes()
            for marker in (b"private-error-body-marker", b"private-error-reason-marker",
                           b"private-transport-error-marker", b"synthetic_offline_key_only"):
                self.assertNotIn(marker, data)

    def test_http_400_keeps_only_redacted_status_and_refuses_replay(self):
        self.observed_failure("400", "HTTP_NON_200", 400)

    def test_truncated_http_400_keeps_observed_status(self):
        self.observed_failure("truncated", "RESPONSE_UNUSABLE", 400, "PARTIAL_RESPONSE")

    def test_oversized_http_400_keeps_observed_status(self):
        self.observed_failure("oversized", "RESPONSE_UNUSABLE", 400, "RESPONSE_TOO_LARGE")

    def test_invalid_http_400_headers_keep_observed_status(self):
        self.observed_failure("invalid_headers", "RESPONSE_UNUSABLE", 400, "RESPONSE_HEADERS")

    def test_timeout_records_no_http_status(self):
        self.observed_failure("timeout", "NO_HTTP_STATUS", None, "HTTP_OUTCOME_UNKNOWN")

    def test_empty_http_200_is_not_a_receipt(self):
        self.observed_failure("empty200", "EMPTY_HTTP_200", 200)

    @staticmethod
    def memory_http(body, *, declared=None, buffer_mode="length"):
        lines = (b"HTTP/1.1 200 OK", b"Content-Type: application/json; charset=UTF-8",
                 b"Vary: Origin", b"Vary: X-Origin", b"Vary: Referer")
        if buffer_mode == "chunked":
            lines += (b"Transfer-Encoding: chunked",)
            body = f"{len(body):x}".encode() + b"\r\n" + body + b"\r\n0\r\n\r\n"
        elif buffer_mode == "length":
            size = len(body) if declared is None else declared
            lines += (b"Content-Length: " + str(size).encode(),)
        else:
            lines += (b"Connection: close",)
        return b"\r\n".join(lines + (b"", b"")) + body

    def retained_synthetic_body(self, body, *, buffer_mode="length"):
        self.sign()
        raw = self.memory_http(body, buffer_mode=buffer_mode)
        self.assertEqual(self.invoke("send", http_fixture=raw), (0, b"receipt-held\n"))
        self.assertEqual(self.invoke("send", http_fixture=raw), (1, b"refused\n"))
        self.assertEqual((self.root/"observations").read_bytes(), b"1")
        self.assertEqual(self.states(), [("uncertain", "reserved", 21)])
        packet = (self.controls/("owner-test-reply-"+self.offer["nonce"])).read_bytes()
        intent = (self.controls/("owner-test-intent-"+self.offer["nonce"])).read_bytes()
        binding = (self.controls/("nonce-"+self.offer["nonce"])).read_bytes()
        self.assertNotIn(body, packet)
        self.assertFalse(list(self.controls.glob("owner-test-outcome-*")))
        return AESGCM(b"x"*32).decrypt(packet[:12],packet[12:],binding+b"\n"+intent+
                                        b"\nowner-test-quarantine-http-200-json")

    def test_realistic_200_vary_chunked_quarantine_then_strict_synthetic_director(self):
        from test_v3_prism_signed_fixture import MARKER, envelope, wire
        from tools import v3_prism_projection as prism
        from tools.v3_prism_signed_fixture import assess_signed_fixture
        body = wire(envelope(canonical(prism.prism()[1])))
        retained = self.retained_synthetic_body(body, buffer_mode="chunked")
        self.assertEqual(retained, body)
        report = assess_signed_fixture(retained)
        self.assertEqual(report["outcome"], "valid_draft")
        self.assertIn("SOURCE_REVIEW_REQUIRED", report["review"])
        self.assertIs(report["dispatch_authorized"], False)
        self.assertNotIn(MARKER, canonical(report))

    def test_malformed_json_can_be_quarantined_but_not_validated_as_director_result(self):
        from tools.v3_prism_signed_fixture import assess_signed_fixture
        body = b'{"fixture":"intentionally incomplete"'
        retained = self.retained_synthetic_body(body, buffer_mode="close")
        self.assertEqual(retained, body)
        with self.assertRaises(ValueError):
            assess_signed_fixture(retained)

    def test_http_200_truncated_body_is_held_with_exact_transport_code(self):
        self.observed_failure(None, "RESPONSE_UNUSABLE", 200, "PARTIAL_RESPONSE",
                              http_fixture=self.memory_http(b"{}", declared=55))

    def test_http_200_declared_body_limit_is_held_with_exact_transport_code(self):
        self.observed_failure(None, "RESPONSE_UNUSABLE", 200, "RESPONSE_TOO_LARGE",
                              http_fixture=self.memory_http(b"{}", declared=524289))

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

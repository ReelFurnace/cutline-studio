"""Owner receipt replay: exact retained bytes, no network or accounting writes."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from cutline.v3.costing import canonical
import test_prism_owner_test as owner_fixture
import test_private_prism_launch as fixture
from test_v3_prism_signed_fixture import envelope, wire
from tools import v3_prism_projection as prism


class OwnerReplyReplay(unittest.TestCase):
    # Reuse the real owner entry fake HTTPS boundary; don't duplicate its tests.
    setUp = owner_fixture.OwnerTest.setUp
    invoke = owner_fixture.OwnerTest.invoke
    memory_http = staticmethod(owner_fixture.OwnerTest.memory_http)
    estimate_offer = owner_fixture.OwnerTest.estimate_offer

    def retained(self, body):
        location, offer = self.estimate_offer()
        status, packet = self.invoke("describe-estimate")
        self.assertEqual(status, 0)
        fixture.private(self.home / "canonical-offer.json", packet)
        fixture.private(location / "approval.json", {"signature": self.owner.sign(packet).hex()})
        self.assertEqual(self.invoke("send-estimate", http_fixture=self.memory_http(body, buffer_mode="chunked")),
                         (0, b"receipt-held\n"))
        script = self.operator.parent / "prism_owner_replay.py"
        shutil.copyfile(Path(__file__).resolve().parents[1] / "operators/prism_owner_replay.py", script)
        return script, self.controls / ("owner-test-reply-" + offer["nonce"])

    def run_replay(self, script, *, network_view="loopback"):
        # In this synthetic, socket-denied subprocess only, stand in for one OS
        # observation. Run the real CLI guard, custody and validation unchanged.
        stub = r"""import runpy,sys
from pathlib import Path
def deny(event,args):
    if event.startswith('socket.'):
        raise AssertionError('replay must not open a socket')
sys.addaudithook(deny)
view = sys.argv.pop(1)
if view != 'native':
    assert view in {'loopback', 'extra'}
    stock = Path.read_text
    def fixture_netdev(path, *args, **kwargs):
        if path == Path('/proc/net/dev'):
            links = ['header', 'header', ' lo: 0']
            if view == 'extra':
                links.append(' fixture_nonloopback: 0')
            return '\n'.join(links)
        return stock(path, *args, **kwargs)
    Path.read_text = fixture_netdev
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0],run_name='__main__')
"""
        p = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", stub, network_view, str(script)],
                           env={}, cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual(p.stderr, b"")
        self.assertNotIn(b"synthetic_offline_key_only", p.stdout)
        return p.returncode, json.loads(p.stdout)

    def test_exact_reply_replays_without_modifying_attempt_or_opening_transport(self):
        original = envelope(canonical(prism.prism()[1]))
        original["id"] = "synthetic_private_provider_identifier"
        body = wire(original)
        script, _ = self.retained(body)
        before = {str(p): sha256(p.read_bytes()).hexdigest() for base in (self.controls, self.store.root)
                  for p in base.iterdir() if p.is_file()}
        rc, report = self.run_replay(script)
        self.assertEqual(rc, 0, report)
        self.assertEqual(report["outcome"], "valid_draft")
        self.assertEqual(report["reply_sha256"], sha256(body).hexdigest())
        self.assertEqual(report["reply_bytes"], len(body))
        self.assertIn("SOURCE_REVIEW_REQUIRED", report["review_requirements"])
        self.assertEqual(report["provider_requests"], 0)
        self.assertIs(report["dispatch_authorized"], False)
        self.assertIs(report["billing_verified"], False)
        self.assertNotIn("synthetic_private_provider_identifier", canonical(report))
        self.assertEqual(self.run_replay(script), (rc, report))
        after = {str(p): sha256(p.read_bytes()).hexdigest() for base in (self.controls, self.store.root)
                 for p in base.iterdir() if p.is_file()}
        self.assertEqual(before, after)
        self.assertEqual((self.root / "observations").read_bytes(), b"1")

    def test_replay_cli_network_guard_is_not_bypassed(self):
        body = wire(envelope(canonical(prism.prism()[1])))
        script, _ = self.retained(body)
        accepted = self.run_replay(script)
        self.assertEqual(accepted[0], 0, accepted)
        refusal = (1, {"outcome": "replay_refused", "dispatch_authorized": False, "provider_requests": 0})
        self.assertEqual(self.run_replay(script, network_view="extra"), refusal)
        native = {line.split(":")[0].strip()
                  for line in Path("/proc/net/dev").read_text().splitlines()[2:]}
        self.assertEqual(self.run_replay(script, network_view="native"),
                         accepted if native == {"lo"} else refusal)

    def test_tamper_is_refused_without_exposing_the_saved_reply(self):
        script, receipt = self.retained(wire(envelope(canonical(prism.prism()[1]))))
        baseline = self.run_replay(script)
        self.assertEqual(baseline[0], 0, baseline)
        self.assertEqual(baseline[1]["outcome"], "valid_draft")
        raw = receipt.read_bytes()
        receipt.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        rc, report = self.run_replay(script)
        self.assertEqual(rc, 1)
        self.assertEqual(report["outcome"], "replay_refused")
        self.assertNotIn("reply_sha256", report)
        receipt.write_bytes(raw)
        self.assertEqual(self.run_replay(script), baseline)

    def test_unrecognized_envelope_keeps_hash_not_body(self):
        body = b'{"private_body_marker":"incomplete"'
        script, _ = self.retained(body)
        rc, report = self.run_replay(script)
        self.assertEqual(rc, 1)
        self.assertEqual(report["outcome"], "unrecognized_response_envelope")
        self.assertEqual(report["reply_sha256"], sha256(body).hexdigest())
        self.assertNotIn("private_body_marker", canonical(report))

    def test_malformed_plan_is_not_accepted(self):
        body = wire(envelope('{"private_bad_plan":"should not be printed"}'))
        script, _ = self.retained(body)
        rc, report = self.run_replay(script)
        self.assertEqual(rc, 1)
        self.assertEqual(report["outcome"], "rejected")
        self.assertTrue(report["validation_codes"])
        self.assertFalse(report["dispatch_authorized"])
        self.assertNotIn("private_bad_plan", canonical(report))

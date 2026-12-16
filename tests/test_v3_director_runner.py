"""Run the unregistered operator boundary against disposable #213 fixtures."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

from cutline.v3 import director_runner as runner
from cutline.v3.api import API_VERSION
import test_v3_director_attempt as fixture


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux operator contract")
class PrivateRunnerTests(unittest.TestCase):
    def setUp(self):
        case = self.case = fixture.DirectorAttemptTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.authz.reserve()
        self.root = case.legacy.root.parent
        (self.root / "TEST_ONLY").write_bytes(b"local cutline")
        self.controls = directory = self.root / "controls"
        directory.mkdir(mode=0o700)
        for name, value in [("epoch", b"8"*64), ("admission.lock", b"")]:
            (directory / name).write_bytes(value)
            (directory / name).chmod(0o600)
        self.pin = [runner.instance_digest(case.legacy.root, directory), case.approval.fingerprint,
                    case.approval.nonce_sha256, case.quote.request_digest]
        self.receipt = directory / ("effect-" + case.approval.nonce_sha256)

    def count(self, name):
        path = self.root / name
        return len(path.read_bytes()) if path.exists() else 0

    def invoke(self, scenario="ordinary", *, recover=False, limit=15, env=None):
        data = {"pin": self.pin, "job": self.case.job_id, "at": self.case.quote.created_at,
                "limit": limit, "case": scenario, "mode": "recover" if recover else "launch"}
        (self.root / "test-input").write_text(json.dumps(data))
        path = Path(__file__).resolve().with_name("director_private_host.py")
        result = subprocess.run([sys.executable, "-I", "-B", "-S", str(path)], cwd=self.root,
                                env=env or {}, capture_output=True, timeout=limit + 6)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        return result.stdout.decode().strip()

    def expect(self, state, count=1):
        current = self.case.ledger.inspect(self.case.attempt)
        self.assertEqual((current["state"], current["ceiling"], current["disposition"]),
                         (state, 21, "reserved"))
        self.assertEqual(self.count("opens"), count)
        self.assertEqual(self.invoke(), "refused")
        self.assertEqual(self.count("opens"), count)

    def test_private_recovery_no_resolve_or_open_and_public_route_stays_disabled(self):
        self.assertEqual(self.invoke(), "retained")
        self.expect("accepted")
        self.assertEqual(self.invoke(recover=True), "retained")
        self.assertEqual([self.count(k) for k in ("transport", "resolved", "opens", "checked")], [1, 1, 1, 2])
        self.assertEqual(self.receipt.stat().st_mode & 0o777, 0o600)
        for file in self.controls.iterdir():
            self.assertNotIn(b"only_injected_offline_token", file.read_bytes())
            self.assertNotIn(b"signature", file.read_bytes())
        result = self.case.call("/api/v3/director/jobs", method="POST", body={
            "api_version": API_VERSION, **self.case.payload_data, "mode": "live"})
        self.assertEqual((result["status"], json.loads(result["body"])["code"]), (409, "DIRECTOR_LIVE_DISABLED"))

    def peer(self, scenario, mode):
        from hashlib import sha256
        from cutline.v3.execution import canonical
        from test_v3_prism_signed_fixture import envelope, wire
        pin = runner.LaunchPin(self.root / "workspace", self.controls, *self.pin)
        (self.root / "peer-launch").write_text(sha256(pin.binding()).hexdigest(), encoding="ascii")
        (self.root / "peer-fixture-response").write_bytes(wire(envelope(canonical(self.case.control))))
        helper = Path(__file__).resolve().with_name("director_fake_peer.py")
        child = subprocess.Popen([sys.executable, "-I", "-B", "-S", str(helper), mode],
                                 cwd=self.root, env={}, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            outcome = self.invoke(scenario)
            stdout, stderr = child.communicate(timeout=6)
            self.assertEqual((stdout, stderr), (b"", b""))
            return outcome, child.returncode
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)

    def test_fake_peer_one_exact_handoff_then_recovery_does_not_send(self):
        self.assertEqual(self.peer("peer", "reply"), ("retained", 0))
        self.assertEqual((self.root / "peer-observed").read_bytes(), b"one exact synthetic request")
        handoff = (self.root / "peer-request").read_bytes()
        self.assertNotIn(b"only_injected_offline_token", handoff)
        self.expect("accepted")
        self.assertEqual(self.invoke(recover=True), "retained")
        self.assertEqual((self.root / "peer-request").read_bytes(), handoff)
        self.assertEqual(self.count("opens"), 1)

    def test_fake_peer_drop_keeps_exposure_and_refuses_replay(self):
        self.assertEqual(self.peer("peer", "drop"), ("held", 0))
        self.assertTrue((self.root / "peer-observed").exists())
        self.assertFalse((self.root / "peer-response").exists())
        self.expect("uncertain")
        self.assertEqual(self.invoke(recover=True), "held")
        self.assertEqual(self.count("opens"), 1)

    def test_fake_peer_refuses_changed_handoff(self):
        self.assertEqual(self.peer("peer-drift", "reply"), ("held", 3))
        self.assertFalse((self.root / "peer-observed").exists())
        self.assertFalse((self.root / "peer-response").exists())
        self.expect("uncertain")

    def test_crash_before_effect_leaves_a_consumed_full_hold(self):
        self.assertEqual(self.invoke("prectrl"), "held")
        self.expect("dispatching")
        self.assertEqual(self.invoke(recover=True), "held")
        self.expect("uncertain")

    def test_crash_after_private_custody_before_record_reopens_exact_ledger_once(self):
        self.assertEqual(self.invoke("postcustody"), "held")
        self.expect("dispatching")
        self.assertEqual(self.invoke(recover=True), "retained")
        self.expect("accepted")
        self.assertEqual(self.count("resolved"), 1)

    def test_wrong_vault_and_changed_bytes_cannot_attest_response(self):
        self.assertEqual(self.invoke("postcustody"), "held")
        self.assertEqual(self.invoke("wrong-vault", recover=True), "held")
        self.expect("uncertain")
        effect = self.receipt.read_bytes()
        self.receipt.write_bytes(effect[:-1] + bytes([effect[-1] ^ 1]))
        self.assertEqual(self.invoke(recover=True), "held")
        self.expect("uncertain")
        self.assertEqual(self.count("checked"), 0)

    def test_timeout_reaps_child_no_second_launch_and_held_after_restart(self):
        started = time.monotonic()
        self.assertEqual(self.invoke("blocked", limit=3), "deadline")
        self.assertLess(time.monotonic() - started, 6)
        pid = int((self.root / "child").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.expect("dispatching")
        self.assertEqual(self.invoke(recover=True), "held")
        self.expect("uncertain")

    def test_preclaim_deadline_burns_slot_and_recovery_latches_invalidation(self):
        self.assertEqual(self.invoke("startup", limit=1), "deadline")
        self.expect("prepared", 0)
        self.assertEqual(self.invoke(recover=True), "held")
        self.case.inspect("prepared", ["director_invalidated"])
        self.assertFalse(self.count("transport"))

    def test_public_token_quotes_cannot_renew_a_prepared_private_attempt(self):
        self.assertEqual(self.invoke("public-prices"), "held")
        self.assertEqual(self.count("incomplete"), 2)
        self.assertEqual(self.count("resolved"), 0)
        self.expect("prepared", 0)
        self.case.inspect("prepared", ["director_invalidated"])
        self.assertEqual(len(self.case.ledger.inspect()), 1)  # only the original fictional hold

    def test_epoch_revoked_during_pin_resolution_cannot_pass_claim(self):
        self.assertEqual(self.invoke("revoke"), "held")
        self.expect("prepared", 0)
        self.case.inspect("prepared", ["director_invalidated"])

    def test_exclusive_lease_restore_marker_dirty_environment_and_epoch_refusals(self):
        with (self.controls / "admission.lock").open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual(self.invoke(), "refused")
        hold = self.root / "RESTORE_HOLD.json"
        hold.touch()
        self.assertEqual(self.invoke(), "refused")
        hold.unlink()
        self.assertEqual(self.invoke(env={"CUTLINE_ENABLE_LIVE": "1"}), "refused")
        (self.controls / "epoch").write_bytes(b"9"*64)
        self.assertEqual(self.invoke(), "refused")
        self.assertEqual(self.count("child"), 0)
        self.assertEqual(self.count("opens"), 0)

    def test_application_child_cannot_create_python_socket(self):
        self.assertEqual(self.invoke("socket"), "held")
        self.assertEqual(self.count("denied"), 1)
        self.expect("prepared", 0)

    def test_invalid_local_reply_cannot_become_effect(self):
        self.assertEqual(self.invoke("malformed"), "held")
        self.expect("uncertain")

    def test_unavailable_verifier_cannot_leak_private_error(self):
        self.assertEqual(self.invoke("bad-verifier"), "held")
        self.expect("uncertain")
        self.assertNotIn("private-adapter-detail", str(self.case.ledger.inspect(self.case.attempt)))

    def test_redirect_remains_unknown_without_second_open(self):
        self.assertEqual(self.invoke("redirect"), "held")
        self.assertFalse(self.receipt.exists())
        self.expect("uncertain")

    def test_unbound_effect_or_interrupted_launch_is_not_new_authority(self):
        for name in (self.receipt.name, "request-" + self.pin[-1] + ".pending"):
            entry = self.controls / name
            entry.write_bytes(b"existing")
            self.assertEqual(self.invoke(), "refused")
            self.assertEqual(entry.read_bytes(), b"existing")
            entry.unlink()
        self.assertEqual(self.count("child"), 0)

    def test_different_approval_never_reaches_transport(self):
        self.pin[1] = "0"*64
        self.assertEqual(self.invoke(), "held")
        self.assertEqual(self.count("transport"), 0)
        self.expect("prepared", 0)

    def test_replacing_account_lock_cannot_reuse_enrollment(self):
        lock = self.case.legacy.root / "account-budget.lock"
        lock.rename(self.root / "original")
        lock.touch(mode=0o600)
        self.assertEqual(self.invoke(), "refused")
        self.assertEqual(self.count("child"), 0)

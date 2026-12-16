"""Independent sender observation on fictional, disposable ledger openings."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cutline.v3 import director_runner as runner
from cutline.v3.api import API_VERSION
from cutline.v3.costing import canonical
from cutline.v3.director_sender import review_once
import test_v3_director_runner as fixture
import test_v3_director_attempt as attempt


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux operator only")
class SenderReviewTests(unittest.TestCase):
    def setUp(self):
        fixture.PrivateRunnerTests.setUp(self)
        case = self.case
        case.legacy.allow_legacy_key = False
        self.launch = runner.LaunchPin(case.legacy.root, self.controls, *self.pin)
        self.marker = self.controls / ("sender-review-" + case.approval.nonce_sha256)
        self.deadline = time.monotonic_ns() + 30_000_000_000
        signer = self.signer = Ed25519PrivateKey.generate()
        self.verifier = signer.public_key().public_bytes_raw()
        # Reconstruct the independent review in test code only. This fixture
        # cannot authenticate any actual owner, quota or billing relationship.
        self.document = {
            "schema": "cutline.director.sender-review-only.v1",
            "launch": sha256(self.launch.binding()).hexdigest(),
            "candidate": "a"*40, "tree": "b"*40, "scope": "owner/default",
            "project": "project-test", "settings_version": "version-test",
            "sealed_settings_sha256": sha256(b"unusable").hexdigest(),
            "terms": "d"*64, "quote": case.quote.digest, "all_in_usd_cents": 21, "request_limit": 1,
            "boot": Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip(),
            "monotonic_deadline_ns": self.deadline,
        }
        self.signature = self.sign()

    def sign(self, **changes):
        return self.signer.sign(canonical({**self.document, **changes}).encode("ascii"))

    def review(self, **kwargs):
        case = self.case
        args = dict(pin=self.launch, journal=case.service, job=case.job_id, request=case.request,
                    approval=case.approval, deadline_ns=self.deadline, reviewer_key=self.verifier,
                    current_signature=lambda cx: self.signature if cx.in_transaction else None)
        return review_once(**{**args, **kwargs})

    def opening(self):
        self.enterContext(runner._lease(self.launch, False))
        attempt.send(self.case.authz, self.case.request, self.case.opener)
        self.case.inspect("dispatching", ["dispatch", "director_opening"])

    def test_exact_sealed_prism_one_slot_no_receipt_no_authority(self):
        self.opening()
        before = self.case.ledger.inspect(self.case.attempt)
        self.assertEqual(self.review(), "matched")
        self.assertEqual(self.marker.read_bytes(), self.launch.binding())
        self.assertEqual(self.marker.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.review(), "held")
        self.assertEqual(self.case.ledger.inspect(self.case.attempt), before)
        self.assertFalse(self.receipt.exists())
        result = self.case.call("/api/v3/director/jobs", method="POST", body={
            "api_version": API_VERSION, **self.case.payload_data, "mode": "live"})
        self.assertEqual((result["status"], json.loads(result["body"])["code"]), (409, "DIRECTOR_LIVE_DISABLED"))

    def test_prepared_or_dispatch_alone_is_not_an_opening(self):
        self.enterContext(runner._lease(self.launch, False))
        self.assertEqual(self.review(), "held")
        self.assertTrue(self.case.authz._claim(self.case.authz._permit))
        self.assertEqual(self.review(), "held")
        self.assertFalse(self.marker.exists())

    def test_account_review_is_independent_of_local_request(self):
        self.opening()
        wrong = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        self.assertEqual(self.review(reviewer_key=wrong), "held")
        for field, bad in dict(scope="other/default", project="other", settings_version="other",
                               candidate="d"*40, tree="a"*40, terms="e"*64, quote="f"*64, boot="other",
                               all_in_usd_cents=22, request_limit=2, monotonic_deadline_ns=self.deadline+1).items():
            with self.subTest(field=field):
                self.assertEqual(self.review(current_signature=Mock(return_value=self.sign(**{field: bad}))), "held")
        self.assertFalse(self.marker.exists())

    def test_request_and_pin_drift_do_not_consume_a_review(self):
        self.opening()
        req = self.case.request
        for changed in (replace(req, body_json=req.body_json+" "), replace(req, timeout_seconds=2),
                        replace(req, provider_account_id="different"), replace(req, credential_version="other")):
            self.assertEqual(self.review(request=changed), "held")
        with self.case.legacy.tx() as cx:
            cx.execute("UPDATE cutline_provider_versions SET ciphertext='replacement' WHERE id='version-test'")
        self.assertEqual(self.review(), "held")
        self.assertFalse(self.marker.exists())

    def test_disable_inherit_and_rotation_all_refuse_original_signature(self):
        self.opening()
        with self.case.legacy.tx() as cx:
            cx.execute("INSERT INTO cutline_provider_versions(id,ciphertext) VALUES ('next','unusable')")
        for enabled, key in ((0, "version-test"), (1, None), (1, "next")):
            with self.subTest(enabled=enabled, key=key):
                with self.case.legacy.tx() as cx:
                    cx.execute("UPDATE cutline_provider_settings SET enabled=?,key_version=?", (enabled, key))
                self.assertEqual(self.review(), "held")
                self.assertFalse(self.marker.exists())
        self.case.inspect("dispatching", ["dispatch", "director_opening"])

    def test_account_headroom_rechecked_without_charging_reservation_twice(self):
        self.opening()
        # Existing 21 cents plus an unrelated 4-cent suggestion, both held.
        self.case.legacy.reserve_topic_suggestion(4)
        before = self.case.ledger.inspect(self.case.attempt)
        for day, month in ((24, 25), (25, 24), (25, 25)):
            with self.subTest(day=day, month=month), patch("cutline.db.DAILY_CAP", day), patch("cutline.db.MONTHLY_CAP", month):
                self.assertEqual(self.review(), "matched" if day == month == 25 else "held")
        self.assertEqual(self.case.ledger.inspect(self.case.attempt), before)

    def test_deadline_quote_expiry_and_revocation(self):
        self.opening()
        with patch("time.monotonic_ns", return_value=self.deadline):
            self.assertEqual(self.review(), "held")
        with patch("time.time", return_value=self.case.quote.expires_at):
            self.assertEqual(self.review(), "held")
        self.assertEqual(self.review(current_signature=Mock(side_effect=RuntimeError("secret"))), "held")
        self.assertFalse(self.marker.exists())
        reader = Mock(side_effect=[self.signature, None])
        self.assertEqual(self.review(current_signature=reader), "held")
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.review(), "held")
        self.case.inspect("dispatching", ["dispatch", "director_opening"])

    def test_active_lease_of_independent_offline_operator(self):
        # Drive the unmodified private runner in a fresh interpreter. Its
        # fixture hangs inside the fake opener after the durable observation.
        self.deadline = time.monotonic_ns() + 6_000_000_000
        self.signature = self.sign(monotonic_deadline_ns=self.deadline)
        self.assertEqual(self.review(), "held")
        with ThreadPoolExecutor(max_workers=1) as pool:
            operator = pool.submit(fixture.PrivateRunnerTests.invoke, self, "blocked", limit=7)
            while not (self.root / "opens").exists() and not operator.done() and time.monotonic_ns() < self.deadline:
                time.sleep(.01)
            self.assertEqual(self.review(), "matched")
            self.assertEqual(operator.result(timeout=14), "deadline")
        self.assertEqual((self.root / "opens").read_bytes(), b"1")
        self.case.inspect("dispatching", ["dispatch", "director_opening"])
        self.assertEqual(fixture.PrivateRunnerTests.invoke(self, recover=True), "held")
        self.case.inspect("uncertain", ["dispatch", "director_opening", "uncertain"])
        self.assertFalse(self.receipt.exists())

    def test_dirty_review_slot_cannot_be_completed(self):
        self.opening()
        self.marker.with_name(self.marker.name + ".pending").touch(mode=0o600)
        self.assertEqual(self.review(), "held")
        self.assertFalse(self.marker.exists())

    def test_expired_lease_even_when_opening_and_signatures_remain(self):
        with runner._lease(self.launch, False):
            attempt.send(self.case.authz, self.case.request, self.case.opener)
        self.assertEqual(self.review(), "held")
        self.assertFalse(self.marker.exists())

    def test_replaced_epoch(self):
        self.opening()
        (self.controls / "epoch").write_bytes(b"7"*64)
        self.assertEqual(self.review(), "held")
        self.assertFalse(self.marker.exists())

    def test_no_consumption_of_recovered_or_pending_receipts(self):
        self.opening()
        self.receipt.with_name(self.receipt.name + ".pending").touch(mode=0o600)
        self.assertEqual(self.review(), "held")
        self.assertFalse(self.marker.exists())

    def test_uncertain_claim_never_reenables_review(self):
        self.opening()
        self.case.authz.record()
        self.assertEqual(self.review(), "held")
        self.case.inspect("uncertain", ["dispatch", "director_opening", "uncertain"])
        self.assertFalse(self.marker.exists())

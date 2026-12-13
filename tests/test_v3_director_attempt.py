"""Real journal, transaction and transport ordering; only test doubles supply authority and I/O."""
from dataclasses import replace
from hashlib import sha256
import json
from multiprocessing import get_context
import os
import time
import unittest
from unittest.mock import Mock, patch

from cutline.db import Conflict, Store
from cutline.provider_settings import DEFAULT_MODELS
from cutline.workspaces import Workspaces
from cutline.v3.api import API_VERSION
from cutline.v3.costing import CATEGORIES, DIRECTOR_NAMESPACE, Charge, Quote, Tariff
from cutline.v3.director import ModelRequest
from cutline.v3.director_attempt import DirectorApproval, DirectorAttempt
from cutline.v3.director_journal import DirectorJournal
from cutline.v3.execution import canonical
from cutline.v3.provider_adapters import INTERACTIONS, TransportRequest
from cutline.v3.provider_http import (ControlledHTTPTransport, HTTPTransportError, PinnedCredential,
                                      request_fingerprint)
from cutline.v3.store import V3Store
from tools import v3_prism_projection as prism
from tools.v3_prism_signed_fixture import assess_signed_fixture
from test_v3_director_execution import BridgeFixture
from test_v3_provider_http import Opener, Response
from test_v3_prism_signed_fixture import MARKER, envelope, wire
import test_v3_prism_projection as projection


def fake_pin(scope, version, account):
    return PinnedCredential(scope, version, account, "only_injected_offline_token")


def transport(auth, opener, resolve=fake_pin):
    assert opener is not None
    return ControlledHTTPTransport(enabled=True, scope=auth.scope, opener=opener, permit_issuer=auth.issue,
                                   claim_permit=auth.claim, credential_resolver=resolve)


def reopen(root, scope, job, request, approval):
    store = Store(root, require_existing=True)
    Workspaces(store)
    return DirectorAttempt(DirectorJournal(V3Store(store, scope)), job, request, approval,
                           current_approval=lambda cx: approval)


def compete(args, barrier, pipe):
    with patch("socket.socket", side_effect=AssertionError("No sockets")), patch.dict(os.environ, {}, clear=True):
        auth = reopen(*args)
        opener = Opener(Response())
        barrier.wait(timeout=30)
        try:
            transport(auth, opener).request(args[3])
        except HTTPTransportError:
            pass
        pipe.send(len(opener.calls))
        pipe.close()


class DirectorAttemptTests(BridgeFixture, unittest.TestCase):
    def setUp(self):
        projection.PrismProjectionTests.setUp(self)  # disposable local account; socket creation denied
        self.enterContext(patch("cutline.v3.provider_http.secure_opener", side_effect=AssertionError("No network")))
        self.enterContext(patch("cutline.provider_settings._decrypt", side_effect=AssertionError("No credentials")))
        ctx = self.post("/api/v3/director/contexts", {"request_id": "source", "sources": self.sources})
        self.payload_data = self.payload(context=ctx, responses=[canonical(self.control)])
        self.job_id = self.post("/api/v3/director/jobs", self.payload_data)["job_id"]
        saved = self.service.view(self.job_id, include_evidence=True)["attempts"][0]
        raw = prism.body_bytes(ModelRequest(**saved["intent"]["request"]))
        self.request = TransportRequest("POST", INTERACTIONS, prism.HEADERS, raw.decode(), "version-test",
                                        "project-test", 10, 524288)
        with self.legacy.tx() as cx:
            cx.execute("INSERT INTO cutline_provider_versions(id,ciphertext) VALUES ('version-test','unusable')")
            cx.execute("INSERT INTO cutline_provider_settings VALUES (1,1,'version-test',?)",
                       (json.dumps(DEFAULT_MODELS),))
        now = int(time.time())
        # Deliberately fictional all-in test amount. Never a tariff or account proof.
        tariff = Tariff("fiction", "v1", "planning_text", 210000, evidence_ref="test:fiction")
        self.quote = Quote("owner/default", DIRECTOR_NAMESPACE + self.job_id, saved["intent_sha256"],
                           request_fingerprint(self.request, self.store.scope), "fixture",
                           (Charge("text", "planning", tariff, 1, 1, 1),),
                           tuple((c, "Not in fixture") for c in sorted(CATEGORIES - {"planning"})), now, now+300)
        self.approval = DirectorApproval("a"*40, "b"*40, "c"*64, "d"*64, 21, self.quote)
        self.current = self.approval
        self.authz = self.bind(self.approval)
        self.ledger = self.authz.ledger
        self.attempt = self.authz.attempt_id
        self.args = (self.legacy.root, self.store.scope, self.job_id, self.request, self.approval)
        self.opener = Opener(Response())

    def bind(self, approval, request=None):
        return DirectorAttempt(self.service, self.job_id, request or self.request, approval,
                               current_approval=lambda cx: self.current)

    def inspect(self, state, actions):
        entry = self.ledger.inspect(self.attempt)
        self.assertEqual((entry["state"], entry["ceiling"], entry["disposition"]), (state, 21, "reserved"))
        self.assertEqual([e["action"] for e in entry["audit"]], ["reserve", "director_bound", *actions])
        return entry

    def test_one_post_unlocked_and_redacted_acceptance_is_not_settlement_or_plan_approval(self):
        self.authz.reserve()
        self.opener = Opener(Response(wire(envelope(canonical(self.control)))))
        original = self.opener.open
        def observe(wire, *, timeout):
            import fcntl
            with (self.legacy.root / "account-budget.lock").open("rb") as lock, self.legacy.tx(timeout=0):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.inspect("dispatching", ["dispatch"])
                self.assertEqual((len(wire.data), sha256(wire.data).hexdigest()), (18521, self.pin["body_sha256"]))
            return original(wire, timeout=timeout)
        self.opener.open = observe
        response = transport(self.authz, self.opener).request(self.request)
        with self.assertRaises(Conflict):
            self.ledger.record_outcome(self.attempt, state="accepted", receipt_ref="job-original")
        with self.assertRaises(Conflict):
            self.bind(replace(self.approval, candidate_sha="2"*40)).record(receipt_sha256="a"*64)
        with self.assertRaises(ValueError):
            self.authz.record(receipt_sha256="job-original")
        self.authz.record(receipt_sha256=sha256(response.body).hexdigest())
        entry = self.inspect("accepted", ["dispatch", "accepted"])
        for marker in (MARKER, "fixture_prism_1", "only_injected_offline_token", "version-test", "project-test"):
            self.assertNotIn(marker, canonical(entry))
        self.assertIn("sha256:", entry["audit"][-1]["evidence_ref"])
        # Validate the separately retained hand-authored text only AFTER booking
        # acceptance. It is not a replacement for the original saved import.
        result = assess_signed_fixture(response.body)
        self.assertEqual((result["outcome"], result["provider_requests"]), ("valid_draft", 0))
        self.assertIn("SOURCE_REVIEW_REQUIRED", result["review"])
        self.assertFalse(result["dispatch_authorized"])
        self.assertIsNone(result["invoice_ceiling"])
        with self.assertRaises(HTTPTransportError):
            transport(reopen(*self.args), self.opener).request(self.request)
        self.assertEqual(len(self.opener.calls), 1)
        source = self.service.view(self.job_id)
        self.assertEqual((source["provider_requests"], source["response_source"]), (0, "offline_import"))

    def test_timeout_and_restart_never_resend_or_release(self):
        self.authz.reserve()
        opener = Opener(TimeoutError("private"))
        with self.assertRaises(HTTPTransportError) as error:
            transport(self.authz, opener).request(self.request)
        self.assertTrue(error.exception.may_have_been_sent)
        self.authz.record()
        self.inspect("uncertain", ["dispatch", "uncertain"])
        with self.assertRaises(HTTPTransportError):
            transport(reopen(*self.args), opener).request(self.request)
        self.assertEqual(len(opener.calls), 1)

    def test_two_processes_one_opener_then_restart_after_claim_lost_ack(self):
        self.authz.reserve()
        ctx = get_context("spawn")
        barrier = ctx.Barrier(2)
        pipes = []
        for _ in range(2):
            receiver, sender = ctx.Pipe(duplex=False)
            proc = ctx.Process(target=compete, args=(self.args, barrier, sender))
            proc.start()
            self.addCleanup(lambda p=proc: p.is_alive() and p.terminate())
            sender.close()
            self.addCleanup(receiver.close)
            pipes.append((proc, receiver))
        for proc, _ in pipes:
            proc.join(45)
            self.assertEqual(proc.exitcode, 0)
        self.assertEqual(sorted(pipe.recv() for _, pipe in pipes), [0, 1])
        self.inspect("dispatching", ["dispatch"])
        with self.assertRaises(HTTPTransportError):
            transport(reopen(*self.args), self.opener).request(self.request)
        self.assertFalse(self.opener.calls)

    def test_no_generic_or_replacement_or_cross_scope_bypass(self):
        with self.assertRaises(Conflict):
            self.ledger.reserve(self.quote, attempt_id="other", approved_cents=21, run_cap_cents=21,
                                credential_version="version-test", provider_model=prism.MODEL)
        self.authz.reserve()
        with self.assertRaises(Conflict):
            self.ledger.mark_dispatching(self.attempt)
        self.current = replace(self.approval, nonce_sha256="e"*64)
        with self.assertRaises(Conflict):
            self.bind(self.current).reserve()
        with self.assertRaises(Conflict):
            self.bind(replace(self.approval, quote=replace(self.quote, scope="other/default")))
        self.assertIsNone(self.authz.issue(self.store.scope, self.quote.request_digest, "poll"))
        self.inspect("prepared", [])

    def test_body_or_fingerprint_drift_or_no_authenticated_grant_never_reserves(self):
        for change in (dict(body_json="{}"), dict(timeout_seconds=9), dict(provider_account_id="other")):
            with self.subTest(change=change), self.assertRaises(Conflict):
                self.bind(self.approval, replace(self.request, **change))
        other = replace(self.request, body_json="{}")
        with self.assertRaises(Conflict):
            self.bind(replace(self.approval, quote=replace(self.quote,
                      request_digest=request_fingerprint(other, self.store.scope))), other)
        for invalid in (None, True, replace(self.approval, candidate_sha="1"*40),
                        replace(self.approval, tree_sha="2"*40), replace(self.approval, terms_sha256="3"*64)):
            self.current = invalid
            with self.assertRaises(Conflict):
                self.authz.reserve()
        self.assertEqual(self.ledger.inspect(), [])

    def test_expired_before_issue_is_latched_even_after_clock_rollback(self):
        self.authz.reserve()
        resolve = Mock(side_effect=fake_pin)
        with patch("cutline.v3.director_attempt.time.time", return_value=self.quote.expires_at):
            with self.assertRaises(HTTPTransportError):
                transport(self.authz, self.opener, resolve).request(self.request)
        with self.assertRaises(HTTPTransportError):
            transport(reopen(*self.args), self.opener, resolve).request(self.request)
        self.inspect("prepared", ["director_invalidated"])
        resolve.assert_not_called()
        self.assertFalse(self.opener.calls)

    def test_changed_source_or_stored_quote_does_not_reach_the_opener(self):
        self.current = replace(self.approval, quote=replace(self.quote, revision_id="0"*64))
        with self.assertRaises(Conflict):
            self.bind(self.current).reserve()
        self.current = self.approval
        self.authz.reserve()
        with self.legacy.tx() as cx:
            cx.execute("UPDATE v3_spend_reservations SET quote_json='{}' WHERE attempt_id=?", (self.attempt,))
        with self.assertRaises(HTTPTransportError):
            transport(self.authz, self.opener).request(self.request)
        self.inspect("prepared", [])
        self.assertFalse(self.opener.calls)

    def test_revoked_during_reserve_rolls_back_audit_and_hold(self):
        def revoked(cx):
            if cx.execute("SELECT 1 FROM v3_spend_events WHERE action='director_bound'").fetchone():
                return None
            return self.approval
        self.authz.current_approval = revoked
        with self.assertRaises(Conflict):
            self.authz.reserve()
        self.assertEqual(self.ledger.inspect(), [])
        with self.legacy.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_events").fetchone()[0], 0)

    def test_pending_suggestion_counts_in_account_recheck_after_issue(self):
        self.legacy.reserve_topic_suggestion(5)
        self.authz.reserve()
        with patch("cutline.db.DAILY_CAP", 25), self.assertRaises(HTTPTransportError):
            transport(self.authz, self.opener).request(self.request)
        self.inspect("prepared", [])
        self.assertFalse(self.opener.calls)

    def test_changed_saved_provenance_invalidates_pending_permission(self):
        self.authz.reserve()
        changed = self.service.view(self.job_id, include_evidence=True)
        changed["response_provenance"] = None
        with patch.object(self.service, "view", return_value=changed), self.assertRaises(HTTPTransportError):
            transport(self.authz, self.opener).request(self.request)
        self.inspect("prepared", ["director_invalidated"])
        self.assertFalse(self.opener.calls)

    def test_settings_change_after_issue_never_uses_different_pin_or_fallback(self):
        self.authz.reserve()
        def rotate(*args):
            with self.legacy.tx() as cx:
                cx.execute("UPDATE cutline_provider_settings SET key_version=NULL")
            return fake_pin(*args)
        with self.assertRaises(HTTPTransportError):
            transport(self.authz, self.opener, rotate).request(self.request)
        self.inspect("prepared", ["director_invalidated"])
        self.assertFalse(self.opener.calls)

    def test_late_revocation_rolls_back_intent_but_keeps_hold_and_tombstone(self):
        self.authz.reserve()
        def revoked(cx):
            self.assertTrue(cx.in_transaction)
            state = self.ledger._row(cx, self.attempt)["state"]
            return self.approval if state == "prepared" else None
        self.authz.current_approval = revoked
        with self.assertRaises(HTTPTransportError):
            transport(self.authz, self.opener).request(self.request)
        self.inspect("prepared", ["director_invalidated"])
        with self.assertRaises(HTTPTransportError):
            transport(reopen(*self.args), self.opener).request(self.request)
        self.assertFalse(self.opener.calls)

    def test_route_still_closed_and_missing_account_binding_refused(self):
        result = self.call("/api/v3/director/jobs", method="POST",
                           body={"api_version": API_VERSION, **self.payload_data, "mode": "live"})
        self.assertEqual(result["status"], 409)
        self.assertIn("DIRECTOR_LIVE_DISABLED", result["body"])
        self.legacy.account_budget = None
        with self.assertRaises(Conflict):
            self.authz.reserve()
        self.assertEqual(self.ledger.inspect(), [])

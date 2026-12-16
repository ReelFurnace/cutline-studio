"""Real journal, transaction and transport ordering; only test doubles supply authority and I/O."""
from dataclasses import replace
from hashlib import sha256
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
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
from cutline.v3.director_attempt import DirectorApproval, DirectorAttempt, RetainedReceipt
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


def send(auth, request, opener, resolve=fake_pin):
    transport = ControlledHTTPTransport(enabled=True, scope=auth.scope, opener=opener, credential_resolver=resolve)
    return auth.exchange(request, transport=transport)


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
            send(auth, args[3], opener)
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
        self.retained = None
        self.authz = self.bind(self.approval)
        self.ledger = self.authz.ledger
        self.attempt = self.authz.attempt_id
        self.args = (self.legacy.root, self.store.scope, self.job_id, self.request, self.approval)
        self.opener = Opener(Response())

    def bind(self, approval, request=None):
        return DirectorAttempt(self.service, self.job_id, request or self.request, approval,
                               current_approval=lambda cx: self.current, retained_receipt=lambda: self.retained)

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
                self.inspect("dispatching", ["dispatch", "director_opening"])
                self.assertEqual((len(wire.data), sha256(wire.data).hexdigest()), (17676, self.pin["body_sha256"]))
            return original(wire, timeout=timeout)
        self.opener.open = observe
        response = send(self.authz, self.request, self.opener)
        with self.assertRaises(Conflict):
            self.ledger.record_outcome(self.attempt, state="accepted", receipt_ref="job-original")
        receipt = RetainedReceipt(self.attempt, self.quote.request_digest, self.approval.fingerprint,
                                  sha256(response.body).hexdigest())
        for bad in ("a"*64, replace(receipt, attempt_id="other"), replace(receipt, request_digest="1"*64),
                    replace(receipt, approval_digest="2"*64), replace(receipt, receipt_sha256="job-original")):
            self.retained = bad
            with self.assertRaises(Conflict):
                self.authz.record()
        self.retained = receipt
        with self.assertRaises(Conflict):
            self.bind(replace(self.approval, candidate_sha="2"*40)).record()
        self.authz.record()
        entry = self.inspect("accepted", ["dispatch", "director_opening", "uncertain", "accepted"])
        self.refuse_generic_mutation()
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
            send(reopen(*self.args), self.request, self.opener)
        self.assertEqual(len(self.opener.calls), 1)
        source = self.service.view(self.job_id)
        self.assertEqual((source["provider_requests"], source["response_source"]), (0, "offline_import"))

    def test_timeout_and_restart_never_resend_or_release(self):
        self.authz.reserve()
        opener = Opener(TimeoutError("private"))
        with self.assertRaises(HTTPTransportError) as error:
            send(self.authz, self.request, opener)
        self.assertTrue(error.exception.may_have_been_sent)
        self.assertIsNone(error.exception.__context__)
        self.assertIsNone(error.exception.__cause__)
        self.inspect("uncertain", ["dispatch", "director_opening", "uncertain"])
        self.authz.record()
        self.inspect("uncertain", ["dispatch", "director_opening", "uncertain"])
        self.refuse_generic_mutation()
        with self.assertRaises(HTTPTransportError):
            send(reopen(*self.args), self.request, opener)
        self.assertEqual(len(opener.calls), 1)

    def test_private_reader_failures_leave_no_chain_no_leak_and_no_replay(self):
        def fail(*args):
            raise RuntimeError(MARKER) from ValueError(MARKER)

        def refused(error, call):
            output = StringIO()
            with (self.assertNoLogs(level="DEBUG"), redirect_stdout(output), redirect_stderr(output),
                  self.assertRaises(error) as caught):
                call()
            self.assertIsNone(caught.exception.__context__)
            self.assertIsNone(caught.exception.__cause__)
            self.assertNotIn(MARKER, repr(caught.exception))
            self.assertEqual(output.getvalue(), "")

        for boundary in (patch.object(self.authz, "current_approval", fail),
                         patch.object(self.service, "view", side_effect=RuntimeError(MARKER)),
                         patch("cutline.v3.director_attempt._eligible", side_effect=RuntimeError(MARKER))):
            with boundary:
                refused(Conflict, self.authz.reserve)
        self.assertEqual(self.ledger.inspect(), [])
        self.authz.reserve()
        refused(HTTPTransportError, lambda: send(self.authz, self.request, self.opener, fail))
        self.assertFalse(self.opener.calls)
        send(self.authz, self.request, self.opener)
        with patch.object(self.authz, "_retained_receipt", fail):
            refused(Conflict, self.authz.record)
        reopened = reopen(*self.args)
        entry = self.inspect("uncertain", ["dispatch", "director_opening", "uncertain"])
        self.assertEqual(reopened.ledger.inspect(self.attempt), entry)
        self.assertNotIn(MARKER, canonical(entry))
        refused(HTTPTransportError, lambda: send(reopened, self.request, self.opener))
        self.assertEqual(len(self.opener.calls), 1)

    def test_outcome_storage_unavailable_retains_consumed_claim(self):
        self.authz.reserve()
        send(self.authz, self.request, self.opener)
        with (patch.object(self.authz, "_retained_receipt", side_effect=RuntimeError(MARKER)),
              patch.object(self.ledger, "_record_outcome", side_effect=RuntimeError(MARKER)) as write,
              self.assertRaises(Conflict) as failure):
            self.authz.record()
        write.assert_called_once()
        self.assertNotIn(MARKER, repr(failure.exception))
        self.assertIsNone(failure.exception.__context__)
        self.inspect("dispatching", ["dispatch", "director_opening"])
        with self.assertRaises(HTTPTransportError):
            send(reopen(*self.args), self.request, self.opener)
        self.assertEqual(len(self.opener.calls), 1)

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
        self.inspect("dispatching", ["dispatch", "director_opening"])
        self.refuse_generic_mutation()
        with self.assertRaises(HTTPTransportError):
            send(reopen(*self.args), self.request, self.opener)
        self.assertFalse(self.opener.calls)

    def test_only_explicit_opener_and_no_foreign_authority(self):
        self.authz.reserve()
        resolver = Mock(side_effect=fake_pin)
        transport = ControlledHTTPTransport(scope=self.store.scope, credential_resolver=resolver, opener=self.opener)
        with self.assertRaises(HTTPTransportError):
            self.authz.exchange(self.request, transport=transport)
        transport.enabled = True
        for change in (dict(opener=None), dict(scope=None), dict(permit_issuer=Mock()), dict(claim_permit=Mock())):
            with patch.multiple(transport, **change), self.assertRaises(HTTPTransportError):
                self.authz.exchange(self.request, transport=transport)
        resolver.assert_not_called()
        self.assertFalse(self.opener.calls)
        self.inspect("prepared", [])
        with patch.object(transport, "request", side_effect=AssertionError("borrow only injected dependencies")):
            self.authz.exchange(self.request, transport=transport)
        self.assertIsNone(transport.claim_permit)
        self.assertIsNone(transport.permit_issuer)
        self.assertIs(transport.opener, self.opener)
        self.assertEqual(len(self.opener.calls), 1)

    def test_elapsed_final_observation_cannot_extend_transport_deadline(self):
        self.authz.reserve()
        guard = self.authz._before_open
        def slow_guard():
            result = guard()
            self.enterContext(patch("cutline.v3.director_attempt.time.monotonic", return_value=time.monotonic() + 20))
            return result
        with patch.object(self.authz, "_before_open", slow_guard), self.assertRaises(HTTPTransportError) as error:
            send(self.authz, self.request, self.opener)
        self.assertEqual(error.exception.code, "TRANSPORT_DEADLINE")
        self.assertFalse(error.exception.may_have_been_sent)
        self.assertFalse(self.opener.calls)
        self.inspect("uncertain", ["dispatch", "director_opening", "uncertain"])

    def test_no_generic_or_replacement_or_cross_scope_bypass(self):
        with self.assertRaises(Conflict):
            self.ledger.reserve(self.quote, attempt_id="other", approved_cents=21, run_cap_cents=21,
                                credential_version="version-test", provider_model=prism.MODEL)
        self.authz.reserve()
        self.refuse_generic_mutation()
        with self.assertRaises(Conflict):
            self.ledger.mark_dispatching(self.attempt)
        self.current = replace(self.approval, nonce_sha256="e"*64)
        with self.assertRaises(Conflict):
            self.bind(self.current).reserve()
        with self.assertRaises(Conflict):
            self.bind(replace(self.approval, quote=replace(self.quote, scope="other/default")))
        self.assertIsNone(self.authz._issue(self.store.scope, self.quote.request_digest, "poll"))
        self.inspect("prepared", [])

    @staticmethod
    def reconcile(ledger, attempt, kind="confirmed_no_charge"):
        charge = kind == "confirmed_charge"
        return ledger.reconcile(attempt, evidence_id="example", kind=kind, amount_cents=1 if charge else 0,
                                actor="operator", reason="Placeholder evidence", evidence_ref="example",
                                billing_at=int(time.time()) if charge else None, expected_version=0)

    def refuse_generic_mutation(self):
        before = self.ledger.inspect(self.attempt)
        # The exact generic replay used to return the protected reservation.
        with self.assertRaises(Conflict):
            self.ledger.reserve(self.quote, attempt_id=self.attempt, approved_cents=21, run_cap_cents=21,
                                credential_version="version-test", provider_model=prism.MODEL)
        with self.assertRaises(Conflict):
            self.ledger.mark_dispatching(self.attempt)
        with self.assertRaises(Conflict):
            self.ledger.record_outcome(self.attempt, state="uncertain")
        with self.assertRaises(Conflict):
            self.ledger.record_outcome(self.attempt, state="accepted", receipt_ref="sha256:" + "a"*64)
        for kind in ("confirmed_no_charge", "correction", "proven_not_dispatched", "confirmed_charge"):
            with self.subTest(kind=kind), self.assertRaises(Conflict):
                self.reconcile(self.ledger, self.attempt, kind)
        self.assertEqual(self.ledger.inspect(self.attempt), before)
        with self.legacy.tx(False) as cx:
            self.assertFalse(cx.execute("SELECT 1 FROM v3_spend_evidence WHERE attempt_id=?",
                                        (self.attempt,)).fetchone())

    def test_ordinary_ledger_can_still_replay_dispatch_and_reconcile(self):
        q = replace(self.quote, run_id="ordinary", request_digest="a"*64)
        def reserve():
            return self.ledger.reserve(q, attempt_id="ordinary", approved_cents=21, run_cap_cents=21,
                                       credential_version="version-test", provider_model=prism.MODEL)
        self.assertEqual(reserve(), reserve())
        self.assertTrue(self.ledger.mark_dispatching("ordinary"))
        self.assertFalse(self.ledger.mark_dispatching("ordinary"))
        self.ledger.record_outcome("ordinary", state="uncertain")
        result = self.reconcile(self.ledger, "ordinary")
        self.assertEqual((result["state"], result["ceiling"]), ("released", 0))
        self.assertEqual(self.reconcile(self.ledger, "ordinary"), result)

    def test_claim_alone_is_not_proof_of_acceptance(self):
        self.authz.reserve()
        permit = self.authz._issue(self.store.scope, self.quote.request_digest, "create")
        self.assertFalse(self.authz._claim(replace(permit)))
        self.assertTrue(self.authz._claim(permit))
        with self.assertRaises(TypeError):
            self.authz.record(receipt_sha256="a"*64)
        self.retained = RetainedReceipt(self.attempt, self.quote.request_digest, self.approval.fingerprint, "b"*64)
        with self.assertRaises(Conflict):
            self.authz.record()
        reopen(*self.args).record()  # no trusted reader installed
        self.inspect("uncertain", ["dispatch", "uncertain"])
        self.refuse_generic_mutation()

    def refuse_after_claim(self, change):
        self.authz.reserve()
        claim = self.authz._claim
        def claim_then_change(permit):
            self.assertTrue(claim(permit))
            change()
            return True
        with patch.object(self.authz, "_claim", claim_then_change), self.assertRaises(HTTPTransportError) as error:
            send(self.authz, self.request, self.opener)
        self.assertFalse(error.exception.may_have_been_sent)
        self.inspect("uncertain", ["dispatch", "uncertain"])
        self.refuse_generic_mutation()
        with self.assertRaises(HTTPTransportError):
            send(reopen(*self.args), self.request, self.opener)
        self.assertFalse(self.opener.calls)

    def test_revocation_after_committed_claim_stops_before_opener(self):
        self.refuse_after_claim(lambda: setattr(self, "current", None))

    def test_expiry_after_committed_claim_stops_before_opener(self):
        self.refuse_after_claim(lambda: self.enterContext(
            patch("cutline.v3.director_attempt.time.time", return_value=self.quote.expires_at)))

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

    def test_old_v1_wire_and_matching_fixture_quote_cannot_reserve_in_v2(self):
        # Reconstitute the original constrained grammar independently, using the
        # untouched Director schema and the preserved historical pin.
        req, _ = prism.evaluate(canonical(self.control))
        body = json.loads(self.request.body_json)
        def restore_range_bounds(prior, slim):
            for key in ("minimum", "maximum", "minItems", "maxItems"):
                if key in prior:
                    slim[key] = prior[key]
            for name, schema in prior.get("properties", {}).items():
                restore_range_bounds(schema, slim["properties"][name])
            if "items" in prior:
                restore_range_bounds(prior["items"], slim["items"])
        restore_range_bounds(req.response_schema, body["response_format"]["schema"])
        old_body = canonical(body)
        previous = json.loads((prism.FIXTURES / "prism-interactions-projection-v1.json").read_bytes())
        self.assertEqual((len(old_body.encode()), sha256(old_body.encode()).hexdigest()),
                         (previous["body_bytes"], previous["body_sha256"]))
        old = replace(self.request, body_json=old_body)
        previous_quote = replace(self.quote, request_digest=request_fingerprint(old, self.store.scope))
        prior = replace(self.approval, quote=previous_quote)
        self.current = prior
        with self.assertRaises(Conflict):
            self.bind(prior, old)
        self.assertEqual(self.ledger.inspect(), [])

    def test_expired_before_issue_is_latched_even_after_clock_rollback(self):
        self.authz.reserve()
        resolve = Mock(side_effect=fake_pin)
        with patch("cutline.v3.director_attempt.time.time", return_value=self.quote.expires_at):
            with self.assertRaises(HTTPTransportError):
                send(self.authz, self.request, self.opener, resolve)
        with self.assertRaises(HTTPTransportError):
            send(reopen(*self.args), self.request, self.opener, resolve)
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
            send(self.authz, self.request, self.opener)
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
            send(self.authz, self.request, self.opener)
        self.inspect("prepared", [])
        self.assertFalse(self.opener.calls)

    def test_changed_saved_provenance_invalidates_pending_permission(self):
        self.authz.reserve()
        changed = self.service.view(self.job_id, include_evidence=True)
        changed["response_provenance"] = None
        with patch.object(self.service, "view", return_value=changed), self.assertRaises(HTTPTransportError):
            send(self.authz, self.request, self.opener)
        self.inspect("prepared", ["director_invalidated"])
        self.assertFalse(self.opener.calls)

    def test_settings_change_after_issue_never_uses_different_pin_or_fallback(self):
        self.authz.reserve()
        def rotate(*args):
            with self.legacy.tx() as cx:
                cx.execute("UPDATE cutline_provider_settings SET key_version=NULL")
            return fake_pin(*args)
        with self.assertRaises(HTTPTransportError):
            send(self.authz, self.request, self.opener, rotate)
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
            send(self.authz, self.request, self.opener)
        self.inspect("prepared", ["director_invalidated"])
        with self.assertRaises(HTTPTransportError):
            send(reopen(*self.args), self.request, self.opener)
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

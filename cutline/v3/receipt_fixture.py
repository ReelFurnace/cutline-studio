"""Default-off, one-shot offline proof of the worker/provider receipt boundary.

The transport is injected by the fixture harness, never selected by account
settings or by an environment flag. The quote uses synthetic rates only.
"""
from dataclasses import replace
import hashlib
import json
import re
import time

from ..admission import AuthorityUnavailable
from ..db import Conflict
from .assets import AssetRevision
from .costing import OMNI_WORKER_FIXTURE_NAMESPACE, _WORKER_CANCEL_EVENTS, _WORKER_SEND_EVENTS
from .execution import canonical
from .plan_admission import PlanAdmission, Purchase
from .provider_adapters import AdapterError, OmniAdapter, PollPolicy, ProviderIdentity, ProviderJournal, prepare_omni_request
from .render import offline_handlers
from .request_prices import purchased_seconds
from .store import V3Store
from .worker import OperationAccepted, OperationPending, Worker


_RETRYABLE_READ = frozenset(("HTTP_RATE_LIMIT", "HTTP_SERVER_ERROR", "TRANSPORT_OUTCOME_UNKNOWN"))
_TERMINAL_STATUS = {
    "failed": "PROVIDER_JOB_FAILED: The original provider operation failed. Review its retained evidence.",
    "cancelled": "PROVIDER_JOB_CANCELLED: The provider cancelled the original operation. Billing is not confirmed.",
    "incomplete": "PROVIDER_RESULT_INCOMPLETE: The original operation has no usable result. Review its retained evidence.",
    "requires_action": "PROVIDER_ACTION_REQUIRED: Automatic recovery stopped at an unsupported provider action.",
    "requires_continuation": "PROVIDER_ACTION_REQUIRED: Automatic recovery stopped at an unsupported provider action.",
}
_READ_HOLDS = {
    "CONTRACT_REVIEW_REQUIRED": "The original result conflicts with its recorded provider contract.",
    "FILE_EXPIRED": "The original provider file is no longer available. Review the retained receipt.",
    "RECEIPT_UNAVAILABLE": "The original provider operation is no longer available. Review the retained receipt.",
    "OPERATION_DEADLINE": "The original operation exceeded its read deadline. Review the retained receipt.",
    "READ_LIMIT_REACHED": "The original operation exhausted its read allowance. Review the retained receipt.",
    "ORIGINAL_CREDENTIAL_UNAVAILABLE": "Restore the original credential to read the saved operation.",
    "CREDENTIAL_PIN_MISMATCH": "The current credential is different. Restore the original credential before reading.",
    "LOCAL_CANCELLED_RECEIPT_RETAINED": "New work stopped. The original operation and estimated exposure are retained.",
    "LOCAL_CANCELLED_DELIVERY_HELD": "The original operation finished, but this cancelled run will not fetch its media.",
    "PROVIDER_READ_NEEDS_REVIEW": "The saved provider read did not produce a usable result. Review the retained evidence.",
}


class _WorkerPurchase(Purchase):
    @property
    def attempt(self):
        return OMNI_WORKER_FIXTURE_NAMESPACE + super().attempt.removeprefix("cohort:v1:")


class ReceiptFixtureAdmission(PlanAdmission):
    """Pin the actual synthetic wire request in a NEW, explicitly opted-in offer."""

    def _request(self, revision, purchase):
        node = next(item for item in revision.nodes if item.node_id == purchase.node_id)
        shot = node.request["shot"]
        generation = shot["generation"]
        return prepare_omni_request({"mode": generation["mode"], "prompt": shot["prompt"],
            "duration_seconds": purchased_seconds(node), "width": generation["width"],
            "height": generation["height"]}, identity=ProviderIdentity(
                self.graph.scope, purchase.quote.run_id, revision.revision_id, node.node_id,
                purchase.attempt, self.schedule.credential_version, self.schedule.provider_account))

    def _build(self, revision, run_id, cap, created):
        offer = super()._build(revision, run_id, cap, created)
        if (len(offer.purchases) != 1 or len(revision.manifest["shots"]) != 1
                or any(n.kind == "audio" for n in revision.nodes)):
            raise Conflict("This offline recovery fixture supports one motion request with intentional silence.")
        original, = offer.purchases
        purchase = _WorkerPurchase(original.node_id, original.model, original.quote)
        request = self._request(revision, purchase)
        return replace(offer, purchases=(replace(purchase, model=request.identity.model,
            quote=replace(purchase.quote, request_digest=request.digest)),))

    def fixture_worker(self, offer, *, handlers, poll_handlers=None):
        raise Conflict("This offer requires its bound synthetic receipt worker.")

    def begin_fixture(self, offer, claim):
        raise Conflict("This offer requires its bound synthetic receipt worker.")

    def worker(self, run_id, *, transport, credential_version, policy=PollPolicy(), clock=time.time,
               allow_fixture_cancel=False):
        # A caller has to opt into the fake cancellation scenario. Studio
        # settings, environment flags and production users cannot enable it.
        if type(allow_fixture_cancel) is not bool:
            raise ValueError("The offline cancellation fixture opt-in must be explicit.")
        return _ReceiptWorker(self, run_id, transport=transport, credential_version=credential_version,
                              policy=policy, clock=clock, allow_fixture_cancel=allow_fixture_cancel)


class _GraphJournal(ProviderJournal):
    def __init__(self, store, ledger, *, allow_fixture_cancel):
        super().__init__(store, ledger)
        self.allow_fixture_cancel = allow_fixture_cancel
        self.claim = None
        self.active_send = None

    def _permit_read(self, cx, attempt_id, operation):
        # Serialized with local cancel in the same workspace writer
        # transaction that records this individual read intent.
        context = self.claim
        if context is None:
            raise Conflict("The offline result read needs its original graph claim.")
        claim = context.claim
        current = self.store._current(cx, claim, ("accepted",))
        row = cx.execute("SELECT p.receipt,p.cancel_requested,p.cancel_count,s.state,s.disposition,s.receipt_ref "
                         "FROM v3_provider_attempts p JOIN v3_spend_reservations s "
                         "ON p.attempt_id=s.attempt_id WHERE p.attempt_id=? AND s.scope=? "
                         "AND s.run_id=? AND s.revision_id=?",
                         (attempt_id, self.scope, claim.run_id, claim.revision_id)).fetchone()
        if row is None or not claim.receipt or row["receipt"] != claim.receipt or row["receipt_ref"] != claim.receipt:
            raise Conflict("The offline read must retain its original receipt.")
        if current["cancel_requested"] and not (
                operation == "poll" and self.allow_fixture_cancel and row["cancel_requested"]
                and row["cancel_count"] == 1 and row["state"] == "accepted" and row["disposition"] == "reserved"):
            raise AdapterError("LOCAL_CANCELLED")

    def _record_receipt(self, cx, attempt_id, receipt, response_digest, *, first):
        if first:
            binding, active = self.ledger._worker_send_evidence(cx, attempt_id)
            if (not active or self.active_send != (attempt_id, binding)
                    or not re.fullmatch(r"[a-f0-9]{64}", response_digest)):
                raise AdapterError("RECEIPT_OPENING_REQUIRED")
            self._event(cx, attempt_id, "worker_receipt", {"opening": binding,
                "receipt_digest": hashlib.sha256(receipt.encode()).hexdigest(),
                "response_digest": response_digest})
        super()._record_receipt(cx, attempt_id, receipt, response_digest, first=first)

    def _matches_producer(self, asset, attempt_id):
        claim = self.claim
        if (claim is None or asset.producer_node_id != claim.node.node_id
                or asset.asset_id != claim.node.asset_id):
            return False
        with self.store.tx(False) as cx:
            row = cx.execute("SELECT producer_attempt_id FROM v3_assets WHERE revision_id=?",
                             (asset.revision_id,)).fetchone()
        return row is not None and row[0] == claim.claim.attempt_id


class _GraphAdapter(OmniAdapter):
    def __init__(self, journal, *, authorize, **kwargs):
        super().__init__(journal, **kwargs)
        self.authorize = authorize

    def _before_io(self, request, operation):
        self.authorize(request)

    def cancel(self, attempt_id):
        raise Conflict("A worker fixture cancellation requires its exact scoped intent.")

    def _asset_binding(self, attempt_id):
        claim = self.journal.claim
        if claim is None:
            raise Conflict("The provider result needs its original graph claim.")
        return claim.node.asset_id, claim.node.node_id, claim.claim.attempt_id


class _ReceiptWorker(Worker):
    def __init__(self, admission, run_id, *, transport, credential_version, policy, clock, allow_fixture_cancel):
        self.admission = admission
        self.allow_fixture_cancel = allow_fixture_cancel
        self.offer = admission.saved_offer(run_id)
        self.purchase, = self.offer.purchases
        self.request = admission._request(admission.graph.load_revision(run_id), self.purchase)
        self.aid = self.purchase.attempt
        self.receipt = None
        self.graph_attempt_id = None
        self.evidence_invalid = False
        graph = admission.graph
        self.journal = _GraphJournal(graph, admission.ledger, allow_fixture_cancel=allow_fixture_cancel)
        self.adapter = _GraphAdapter(self.journal, authorize=self._require_dispatch_authority,
            transport=transport, credential_version=credential_version,
            provider_account_id=admission.schedule.provider_account, policy=policy, clock=clock)
        claims = V3Store(graph.legacy, graph.scope, fixture_plan_digest=self.offer.fingerprint,
                         fixture_receipt=self._original_receipt, fixture_poll_ready=self._poll_ready)
        super().__init__(claims, handlers={**offline_handlers(), "video": self._submit},
                         poll_handlers={"video": self._fetch})

    def tick(self, run_id=None):
        if run_id not in (None, self.offer.run_id):
            return False
        return super().tick(self.offer.run_id)

    def _binding(self, attempt, graph_request):
        return canonical({"schema_version": "cutline.omni-worker-opening.v1",
            "offer": self.offer.fingerprint, "quote": self.purchase.quote.digest,
            "request": self.request.digest, "graph_attempt": attempt, "graph_request": graph_request})

    @staticmethod
    def _binding_ref(binding):
        return "sha256:" + hashlib.sha256(binding.encode()).hexdigest()

    def _original_receipt(self, cx, run_id, node_id):
        if (run_id, node_id) != (self.offer.run_id, self.purchase.node_id) or self.evidence_invalid:
            raise Conflict("The original operation evidence cannot be verified.")
        budget = self.admission._existing(cx, self.offer)[self.aid]
        if budget["receipt_ref"] != self.receipt:
            raise Conflict("The original operation differs from its retained reservation.")
        return self.receipt

    @staticmethod
    def _read_hold(code):
        return False, f"{code}: {_READ_HOLDS[code]}"

    def _poll_ready(self, cx, run_id, node_id, attempt_id, receipt):
        # This is a read-only decision inside the existing graph transaction.
        # The normal graph readiness and adapter limits still enforce the
        # actual claim and subsequent I/O independently.
        if (run_id, node_id, attempt_id, receipt) != (
                self.offer.run_id, self.purchase.node_id, self.graph_attempt_id, self.receipt):
            raise Conflict("The saved read does not match its original operation.")
        row = cx.execute("SELECT * FROM v3_provider_attempts WHERE attempt_id=? AND request_digest=? AND receipt=?",
                         (self.aid, self.request.digest, receipt)).fetchone()
        if row is None:
            raise Conflict("The saved read has no verified original operation.")
        if row["contract_hold"]:
            return self._read_hold("CONTRACT_REVIEW_REQUIRED")
        status, error = row["provider_status"], row["error_code"]
        if status in _TERMINAL_STATUS:
            return False, _TERMINAL_STATUS[status]
        stopped = cx.execute("SELECT cancel_requested FROM v3_runs WHERE id=?", (run_id,)).fetchone()
        if stopped is None:
            raise Conflict("The original execution run is no longer available.")
        if stopped[0]:
            # A local cancel is neither confirmed remote cancellation nor
            # permission to download an unneeded result or start another job.
            if status == "completed":
                return self._read_hold("LOCAL_CANCELLED_DELIVERY_HELD")
            financial = self.admission.ledger._row(cx, self.aid)
            if (not self.allow_fixture_cancel or row["cancel_count"] != 1
                    or financial["receipt_ref"] != receipt or financial["state"] != "accepted"
                    or financial["disposition"] != "reserved" or financial["ceiling"] != self.purchase.quote.ceiling_cents):
                return self._read_hold("LOCAL_CANCELLED_RECEIPT_RETAINED")
        if row["asset_revision_id"] is not None:
            # The graph's verified-local-asset path should have caught this;
            # a journal pointer alone is not recoverable ownership evidence.
            return self._read_hold("CONTRACT_REVIEW_REQUIRED")
        if status == "completed" and self.aid in self.adapter._results:
            return True, None  # already-owned inline bytes do not require a GET
        if self.adapter.credential_version is None:
            return self._read_hold("ORIGINAL_CREDENTIAL_UNAVAILABLE")
        if self.adapter.credential_version != self.request.identity.credential_version:
            return self._read_hold("CREDENTIAL_PIN_MISMATCH")
        if error in ("ORIGINAL_CREDENTIAL_UNAVAILABLE", "CREDENTIAL_PIN_MISMATCH"):
            error = None  # original credential is available again; keep its history
        if error is not None and error not in _RETRYABLE_READ:
            return self._read_hold(error if error in _READ_HOLDS else "PROVIDER_READ_NEEDS_REVIEW")
        if status not in (None, "in_progress", "completed"):
            return self._read_hold("CONTRACT_REVIEW_REQUIRED")
        policy, now = self.adapter.policy, self.adapter.clock()
        if row["deadline_at"] is None or now >= row["deadline_at"]:
            return self._read_hold("OPERATION_DEADLINE")
        # URI delivery can require both a Files check and media read. Once
        # the download is throttled, a readiness recheck cannot finish it.
        limits = (("poll", policy.max_polls),)
        if status == "completed" and (row["initial_locator"] or row["latest_locator"]):
            limits = (("file", policy.max_file_polls), ("download", policy.max_downloads))
        counters = {"poll": "poll_count", "file": "file_poll_count", "download": "download_count"}
        if any(row[counters[operation]] >= limit for operation, limit in limits):
            return self._read_hold("READ_LIMIT_REACHED")
        return all(now >= row[f"next_{operation}_at"] for operation, _ in limits), None

    def _require_dispatch_authority(self, request):
        if request != self.request:
            raise Conflict("Only the original scoped request may use the offline transport.")
        if self.dispatch_guard is not None:
            self.dispatch_guard(request.identity.run_id)

    def _pending_cancel(self):
        if not self.allow_fixture_cancel or self.adapter.credential_version != self.request.identity.credential_version:
            return False
        # Cheap read-only preflight. All authoritative evidence is verified
        # again later, inside the actual cancellation-intent writer.
        with self.store.tx(False) as cx:
            row = cx.execute("SELECT p.receipt,p.provider_status,p.deadline_at FROM v3_provider_attempts p "
                             "JOIN v3_spend_reservations s ON p.attempt_id=s.attempt_id "
                             "JOIN v3_runs r ON r.id=s.run_id WHERE p.attempt_id=? AND p.request_digest=? "
                             "AND s.scope=? AND s.run_id=? AND r.cancel_requested=1 AND p.dispatch_count=1 "
                             "AND p.cancel_requested=0 AND p.cancel_count=0 AND p.contract_hold=0 "
                             "AND s.disposition='reserved' AND s.state IN ('dispatching','uncertain','accepted')",
                             (self.aid, self.request.digest, self.admission.ledger.scope, self.offer.run_id)).fetchone()
        return bool(row and row["receipt"] and row["provider_status"] in (None, "in_progress")
                    and row["deadline_at"] is not None and self.adapter.clock() < row["deadline_at"])

    def _recover(self):
        pending_cancel = self._pending_cancel()
        if pending_cancel:
            # Unlike normal node work, recovery precedes the base tick's
            # guard. Denied cancellation must not even consume a local fence.
            self._require_dispatch_authority(self.request)
        super()._recover()  # called under the normal exclusive workspace worker lock
        self.receipt = None
        self.graph_attempt_id = None
        self.evidence_invalid = False
        try:
            with self.journal.guard():
                # The exclusive workspace and journal locks prove the old
                # invocation no longer runs here, not that Google did no work.
                self._restore_opening()
                self._close_send(interrupted=True)
                if self.receipt is not None:
                    self._close_send(interrupted=True, cancellation=True)
                    if pending_cancel:
                        self._maybe_cancel()
        except AuthorityUnavailable:
            raise  # Worker-wide stop, never a local evidence-error hold.
        except (Conflict, ValueError):
            # The normal claim path displays a safe hold rather than retrying
            # a request or exposing provider IDs to a different workspace.
            self.evidence_invalid = True

    def _restore_opening(self):
        with self.store.tx(False) as cx:
            budget = self.admission._existing(cx, self.offer)[self.aid]
            row = cx.execute("SELECT dispatch_count,receipt,request_digest FROM v3_provider_attempts WHERE attempt_id=?",
                             (self.aid,)).fetchone()
            if row is None:
                if (budget["receipt_ref"] is not None
                        or self.admission.ledger._worker_send_evidence(cx, self.aid)[0] is not None):
                    raise Conflict("The original operation journal is unavailable.")
                return
            attempts = cx.execute("SELECT id,request_digest FROM v3_attempts WHERE run_id=? AND node_id=? "
                "AND revision_id=? AND transport='synthetic_offline' "
                "AND state IN ('dispatching','uncertain','accepted','completed') LIMIT 2",
                (self.offer.run_id, self.purchase.node_id, self.request.identity.execution_revision_id)).fetchall()
            openings = cx.execute("SELECT evidence_json FROM v3_provider_events WHERE attempt_id=? "
                                  "AND kind='worker_opening' LIMIT 2", (self.aid,)).fetchall()
            if (len(attempts) != 1 or row["dispatch_count"] != 1 or row["request_digest"] != self.request.digest
                    or [value[0] for value in openings] != [self._binding(*attempts[0])]):
                raise Conflict("The original operation does not have a matching graph opening.")
            expected = self._binding_ref(openings[0][0])
            binding, _ = self.admission.ledger._worker_send_evidence(cx, self.aid)
            if binding is not None and binding != expected:
                raise Conflict("The final submission fence does not match the original graph opening.")
            if row["receipt"] is not None:
                self._verify_receipt(cx, row["receipt"], expected)
        if self.journal.request(self.aid) != self.request:
            raise Conflict("The original wire request is unavailable.")
        receipt = row["receipt"]
        if receipt is None:
            if budget["receipt_ref"] is not None:
                raise Conflict("The original operation journal is unavailable.")
            if budget["state"] == "dispatching":
                self.journal.problem(self.aid, "DISPATCH_UNCERTAIN", uncertain=True)
            return
        if budget["state"] in ("dispatching", "uncertain"):
            # No account lock under the read snapshot. The ledger transition
            # verifies state again; a racing incompatible outcome fails closed.
            self.admission.ledger.record_outcome(self.aid, state="accepted", receipt_ref=receipt)
        elif budget["state"] not in ("accepted", "settled", "corrected", "released") or budget["receipt_ref"] != receipt:
            raise Conflict("The original operation differs from its retained reservation.")
        self.receipt = receipt
        self.graph_attempt_id = attempts[0]["id"]

    def _verify_receipt(self, cx, receipt, expected_binding):
        binding, _ = self.admission.ledger._worker_send_evidence(cx, self.aid)
        if binding != expected_binding or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}", receipt):
            raise Conflict("The original receipt is not bound to its final submission fence.")
        proofs = cx.execute("SELECT evidence_json FROM v3_provider_events WHERE attempt_id=? "
                            "AND kind='worker_receipt' ORDER BY id LIMIT 2", (self.aid,)).fetchall()
        audit = cx.execute("SELECT evidence_json FROM v3_provider_events WHERE attempt_id=? "
                           "AND kind='receipt' ORDER BY id LIMIT 1", (self.aid,)).fetchone()
        if len(proofs) != 1 or audit is None:
            raise Conflict("The original receipt proof is unavailable.")
        recorded = json.loads(audit[0])
        if (not isinstance(recorded, dict) or set(recorded) != {"receipt_digest", "response_digest"}
                or recorded.get("receipt_digest") != hashlib.sha256(receipt.encode()).hexdigest()
                or not isinstance(recorded.get("response_digest"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", recorded["response_digest"])
                or proofs[0][0] != canonical({"opening": binding, **recorded})):
            raise Conflict("The original receipt differs from its durable proof.")

    def _arm_send(self, context):
        ledger = self.admission.ledger
        with self.store.legacy._budget_guard(), self.store.tx() as cx:
            claim = context.claim
            self.admission._require_current(self.offer)
            row = self.admission._existing(cx, self.offer)[self.aid]
            run = ledger._graph_run(cx, row)
            self.store._current(cx, claim, ("dispatching",))
            if (run is None or run["state"] != "running" or self.store._requires_requote(cx, claim.run_id)
                    or row["state"] != "dispatching" or row["receipt_ref"] is not None
                    or row["version"] != 0 or row["disposition"] != "reserved"
                    or row["ceiling"] != self.purchase.quote.ceiling_cents):
                raise Conflict("The original offline submission is no longer authorized.")
            ledger._check_graph_dispatch(cx, row, run)
            self.store.legacy.check_account_budget(cx, 0)
            journal = cx.execute("SELECT phase,dispatch_count,receipt,request_digest,cancel_requested "
                                 "FROM v3_provider_attempts WHERE attempt_id=?", (self.aid,)).fetchone()
            opening = self._binding(claim.attempt_id, claim.request_digest)
            entries = cx.execute("SELECT evidence_json FROM v3_provider_events WHERE attempt_id=? "
                                 "AND kind='worker_opening' LIMIT 2", (self.aid,)).fetchall()
            if (journal is None or tuple(journal) != ("dispatching", 1, None, self.request.digest, 0)
                    or [entry[0] for entry in entries] != [opening]
                    or ledger._worker_send_evidence(cx, self.aid)[0] is not None):
                raise Conflict("The original offline submission has already opened or lacks its evidence.")
            self.admission._require_current(self.offer)
            binding = self._binding_ref(opening)
            public = ledger._public(row)
            ledger._event(cx, self.aid, _WORKER_SEND_EVENTS[0], "service",
                          "Final bound offline submission fence committed before transport", binding, public, public)
        return binding

    def _close_send(self, *, interrupted=False, cancellation=False):
        ledger = self.admission.ledger
        actions = _WORKER_CANCEL_EVENTS if cancellation else _WORKER_SEND_EVENTS
        # Poll/idle calls normally only read. Do not take the account mutex
        # unless there really is an opening to retire.
        with self.store.tx(False) as cx:
            if not ledger._worker_send_evidence(cx, self.aid, cancellation=cancellation)[1]:
                return
        with self.store.legacy._budget_guard(), self.store.tx() as cx:
            binding, active = ledger._worker_send_evidence(cx, self.aid, cancellation=cancellation)
            if active:
                if cancellation:
                    opened, opening_active = ledger._worker_send_evidence(cx, self.aid)
                    saved = cx.execute("SELECT receipt,cancel_count,cancel_requested FROM v3_provider_attempts "
                                       "WHERE attempt_id=?", (self.aid,)).fetchone()
                    if (self.receipt is None or opened != binding or opening_active or saved is None
                            or tuple(saved) != (self.receipt, 1, 1)):
                        raise Conflict("The offline cancellation fence does not match the original receipt.")
                public = ledger._public(ledger._row(cx, self.aid))
                reason = ("Interrupted offline transport fenced on workspace recovery" if interrupted
                          else "Local offline transport invocation ended")
                ledger._event(cx, self.aid, actions[1], "service", reason, binding, public, public)

    def _maybe_cancel(self):
        # Caller already owns both local worker and journal fences. Do not
        # try to acquire the provider lock again via the standalone adapter.
        ledger = self.admission.ledger
        with self.store.tx(False) as cx:
            run = cx.execute("SELECT cancel_requested FROM v3_runs WHERE id=?",
                             (self.offer.run_id,)).fetchone()
        if not run or not run[0]:
            return
        if self.adapter.credential_version != self.request.identity.credential_version:
            return
        self._require_dispatch_authority(self.request)
        with self.store.legacy._budget_guard(), self.store.tx() as cx:
            row = self.admission._existing(cx, self.offer)[self.aid]
            run = ledger._graph_run(cx, row)
            saved = cx.execute("SELECT phase,provider_status,contract_hold,cancel_count,cancel_requested,"
                               "deadline_at,receipt,request_digest FROM v3_provider_attempts WHERE attempt_id=?",
                               (self.aid,)).fetchone()
            if (run is None or not run["cancel_requested"] or run["revision_id"] != self.request.identity.execution_revision_id
                    or row["state"] != "accepted" or row["receipt_ref"] != self.receipt
                    or row["disposition"] != "reserved" or row["ceiling"] != self.purchase.quote.ceiling_cents
                    or saved is None or saved["receipt"] != self.receipt or saved["request_digest"] != self.request.digest
                    or saved["provider_status"] not in (None, "in_progress") or saved["contract_hold"]
                    or saved["cancel_count"] or saved["cancel_requested"] or saved["deadline_at"] is None
                    or self.adapter.clock() >= saved["deadline_at"]):
                return
            binding, sending = ledger._worker_send_evidence(cx, self.aid)
            if binding is None or sending or ledger._worker_send_evidence(cx, self.aid, cancellation=True)[0] is not None:
                return
            self._verify_receipt(cx, self.receipt, binding)
            self.adapter._check_pin(self.request)
            cx.execute("UPDATE v3_provider_attempts SET cancel_requested=1,cancel_count=1,"
                       "next_poll_at=max(next_poll_at,?),updated=unixepoch() WHERE attempt_id=?",
                       (self.adapter.clock() + self.adapter.policy.initial_delay_seconds, self.aid))
            self.journal._event(cx, self.aid, "cancel_requested", {"financial_outcome": "unknown",
                                "releases_reservation": False})
            public = ledger._public(row)
            ledger._event(cx, self.aid, _WORKER_CANCEL_EVENTS[0], "service",
                          "Original offline cancellation fence committed before transport", binding, public, public)
        try:
            self.adapter._send_cancel(self.request, self.receipt)
        except AuthorityUnavailable:
            raise
        except (AdapterError, Conflict) as error:
            self.journal.problem(self.aid, getattr(error, "code", "CANCELLATION_UNCERTAIN"))
        finally:
            self._close_send(cancellation=True)

    def _submit(self, context, destination):
        if self.evidence_invalid or context.node.node_id != self.purchase.node_id:
            raise Conflict("This graph does not match the approved offline operation.")
        with self.journal.guard():
            self.adapter._check_pin(self.request)
            self.journal._budget(self.request)

            def record_opening(cx):
                self.journal._prepare(cx, self.request)
                self.journal._dispatching(cx, self.aid, self.adapter.clock(), self.adapter.policy)
                # Link the three distinct identities atomically with dispatch
                # count and budget/graph intent, before any synthetic I/O.
                cx.execute("INSERT INTO v3_provider_events(attempt_id,kind,evidence_json) VALUES "
                           "(?,'worker_opening',?)", (self.aid, self._binding(
                               context.claim.attempt_id, context.claim.request_digest)))

            if not self.admission._begin_fixture(self.offer, context.claim, record_opening=record_opening):
                raise Conflict("This request cannot be dispatched again.")
            try:
                # Settlement/cancel may have won since the provisional graph
                # opening. The last writer commits the one irreversible send
                # decision while the reserve is still protected. Disposition
                # cannot change until the invocation leaves the send fence.
                binding = self._arm_send(context)
                self.journal.active_send = (self.aid, binding)
                self.adapter._send_opened(self.request)
            except AuthorityUnavailable:
                raise
            except (AdapterError, Conflict) as error:
                self.journal.problem(self.aid, getattr(error, "code", "TRANSPORT_OUTCOME_UNKNOWN"), uncertain=True)
            finally:
                if self.journal.active_send is not None:
                    self.journal.active_send = None
                    self._close_send()
            row = self.journal._row(self.aid)
            if row["receipt"] is None:
                raise AdapterError(row["error_code"] or "DISPATCH_UNCERTAIN")
            self._restore_opening()
            raise OperationAccepted(self.receipt)

    def _fetch(self, context, destination):
        if (self.evidence_invalid or context.claim.receipt != self.receipt
                or context.claim.attempt_id != self.graph_attempt_id):
            raise Conflict("Only the original accepted operation can be read.")
        self.journal.claim = context
        try:
            status = self.journal.public(self.aid)
            if status["contract_review_required"]:
                raise AdapterError("CONTRACT_REVIEW_REQUIRED")
            if context.cancelled():
                financial = status["financial"]
                # This decision uses private, scoped intent evidence, not the
                # redacted display DTO. The per-read writer checks it again
                # before a status GET can be recorded.
                if (not self.allow_fixture_cancel or not status["cancel_requested"]
                        or status["provider_status"] == "completed" or financial["state"] != "accepted"
                        or financial["disposition"] != "reserved"
                        or self.journal._row(self.aid)["cancel_count"] != 1):
                    raise OperationPending()
            if status["provider_status"] != "completed":
                status = self.adapter.poll(self.aid)
            if status["provider_status"] == "completed" and not context.cancelled():
                status = self.adapter.download(self.aid)
            if status["asset_revision_id"]:
                return self.assets.get(status["asset_revision_id"])
            # The next eligibility read maps the durable normalized result to
            # a typed hold or a due-time wait. Do not attempt recovery again
            # here, release funds, or expose a raw provider message.
            raise OperationPending()
        finally:
            self.journal.claim = None

    def _handler_asset(self, context, result):
        return result if isinstance(result, AssetRevision) and context.node.node_id == self.purchase.node_id else None

    def _complete(self, context, asset_revision_id):
        if context.node.node_id == self.purchase.node_id:
            if self.evidence_invalid or context.claim.attempt_id != self.graph_attempt_id:
                raise Conflict("Only the original opened attempt can save this result.")
            # The workspace fence is still held; a retained immutable file can
            # finish a crashed delivery without a credential, GET or new copy.
            with self.journal.guard():
                self.journal.claim = context
                try:
                    self.journal.complete_asset(self.aid, asset_revision_id)
                finally:
                    self.journal.claim = None
        super()._complete(context, asset_revision_id)

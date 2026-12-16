"""Unregistered one-use authority for exactly the reviewed sourced Prism POST.

No opener, key reader, account-terms service or route. A future isolated
supervisor must provide a trusted *local* current_approval(cx) which rederives
the authenticated decision (including current project/terms, consent, startup
lease and cancellation) inside the transaction. Never use client/model fields
or an echo of a supplied approval for that callback. An opaque digest is not
authentication. Network I/O must run only after the claim commits.
"""

from dataclasses import asdict, dataclass
from hashlib import sha256
import re
import time

from cutline.db import Conflict
from cutline.provider_settings import _eligible
from .costing import BudgetLedger, DIRECTOR_NAMESPACE, Quote, QuoteInvalidated, canonical, digest
from .director_journal import DirectorJournal
from .execution import digest_json
from .provider_adapters import API_REVISION, INTERACTIONS, TransportRequest
from .provider_http import ControlledHTTPTransport, HTTPTransportError, NetworkPermit, request_fingerprint


# Independently reviewed first attempt only. A different prompt, schema,
# request projection or API revision needs fresh review, not a config switch.
_BODY = "481909f1014f99777453314738b09f0a4a9bf3589856a0f4ff2e0395f3839b4a"
_PROMPT = "38bd7f372ce3ae8a14d7c3127cd007e45d9e122b632a6b5702903fa8a4bad930"
_BRIEF = "d2a12fc59cd0ef7f62325875b0094832fd069430bf540f7a80ea42950596f792"
_MODEL = "gemini-3.8-flash"
_UNAVAILABLE = object()


def _observe(callback, *args, **kwargs):
    """Discard private exceptions, including their contexts, before reporting refusal."""
    try:
        return callback(*args, **kwargs)
    except Exception:
        return _UNAVAILABLE


@dataclass(frozen=True)
class DirectorApproval:
    candidate_sha: str
    tree_sha: str
    nonce_sha256: str
    terms_sha256: str
    approved_cents: int
    quote: Quote

    def __post_init__(self):
        if (any(not re.fullmatch("[0-9a-f]{40}", v) for v in (self.candidate_sha, self.tree_sha))
                or any(not re.fullmatch("[0-9a-f]{64}", v) for v in (self.nonce_sha256, self.terms_sha256))
                or type(self.quote) is not Quote or not self.quote.complete
                or {c.category for c in self.quote.charges} != {"planning"}
                or type(self.approved_cents) is not int or not 1 <= self.approved_cents <= 1000000
                or self.approved_cents != self.quote.ceiling_cents):
            raise ValueError("Expected a fully bounded, exact Director approval.")

    @property
    def fingerprint(self):
        return digest(asdict(self))


@dataclass(frozen=True)
class RetainedReceipt:
    """Returned only by a trusted adapter after independently securing the actual response."""
    attempt_id: str
    request_digest: str
    approval_digest: str
    receipt_sha256: str


class DirectorAttempt:
    def __init__(self, journal, job_id, request, approval, *, current_approval, retained_receipt=None):
        if (type(journal) is not DirectorJournal or type(approval) is not DirectorApproval
                or type(request) is not TransportRequest or not callable(current_approval)
                or (retained_receipt is not None and not callable(retained_receipt))):
            raise Conflict("Missing trusted Director authority.")
        self.journal, self.job_id, self.approval = journal, job_id, approval
        self.current_approval = current_approval
        self._retained_receipt = retained_receipt
        self.scope = journal.store.scope
        self.store = journal.store.legacy
        self.ledger = BudgetLedger(self.store, self.scope.account_id + "/" + self.scope.workspace_id)
        self.quote = q = approval.quote
        if (q.scope != self.ledger.scope or q.run_id != DIRECTOR_NAMESPACE + job_id
                or q.request_digest != request_fingerprint(request, self.scope)
                or (request.method, request.url, API_REVISION) != ("POST", INTERACTIONS, "2026-05-20")
                or request.maximum_bytes > 524288 or sha256(request.body_json.encode()).hexdigest() != _BODY):
            raise Conflict("The reviewed Director POST and quote must match.")
        self.attempt_id = DIRECTOR_NAMESPACE + approval.nonce_sha256
        self._permit = NetworkPermit(self.attempt_id, self.scope, q.request_digest, "create",
                                     request.credential_version, request.provider_account_id,
                                     q.created_at, q.expires_at)

    def _approved(self, cx):
        current = self.current_approval(cx)
        return type(current) is DirectorApproval and current.fingerprint == self.approval.fingerprint

    def _current(self, cx):
        # Called under BEGIN IMMEDIATE on this same workspace. The journal's
        # independent read-only replay cannot race another writer.
        view = _observe(self.journal.view, self.job_id, include_evidence=True)
        pin = _observe(_eligible, cx, inherited_key=None, allow_legacy=False)
        if view is _UNAVAILABLE or pin is _UNAVAILABLE:
            raise QuoteInvalidated("Director source or pin unavailable.")
        source, version, models = pin
        saved = cx.execute("SELECT account_id,workspace_id FROM v3_workspace WHERE singleton=1").fetchone()
        if (not saved or tuple(saved) != (self.scope.account_id, self.scope.workspace_id)
                or view["scope"] != self.scope.to_dict() or view["state"] != "valid_draft"
                or view["response_source"] != "offline_import" or view["response_provenance"] != "caller_supplied"
                or len(view["attempts"]) != 1 or view["provider_dispatch_authorized"] is not False
                or source != "workspace" or version != self._permit.credential_version or models["text"] != _MODEL
                or not cx.execute("SELECT 1 FROM cutline_provider_versions WHERE id=?", (version,)).fetchone()):
            raise QuoteInvalidated("The saved Director source, scope or pin changed.")
        intent = view["attempts"][0]["intent"]
        request = intent["request"]
        cap = view["request"]["input"]["quote_ceiling_cents"]
        if (digest_json(intent) != self.quote.revision_id or request["prompt_digest"] != _PROMPT
                or request["brief_digest"] != _BRIEF or (cap is not None and cap < self.approval.approved_cents)
                or _observe(self._approved, cx) is not True
                or not self.quote.created_at <= time.time() < self.quote.expires_at):
            raise QuoteInvalidated("The original Director approval is no longer current.")

    def _guard(self):
        if (self.store.account_budget is None or not getattr(self.store, "workspace_catalog", None)
                or self.store.workspace_id != self.scope.workspace_id
                or self.store.workspace_catalog.budget is not self.store.account_budget):
            raise Conflict("A catalog-bound account budget is required.")
        return self.store._budget_guard()

    def reserve(self):
        """A single purchase envelope. Existing attempts must be inspected, never replaced."""
        q = self.quote
        cap = self.approval.approved_cents
        with self._guard(), self.journal.store.tx() as cx:
            self._current(cx)
            if (cx.execute("SELECT 1 FROM v3_spend_reservations WHERE attempt_id=? OR run_id=? "
                           "OR (scope=? AND request_digest=?) LIMIT 1",
                           (self.attempt_id, q.run_id, q.scope, q.request_digest)).fetchone()
                    or self.ledger._has_plan(cx, q.run_id) or self.ledger._graph_run(cx, {"run_id": q.run_id})):
                raise Conflict("This request already has a spending history.")
            self.store.check_budget(cx, q.run_id, cap, cap)
            now = int(time.time())
            if not q.created_at <= now < q.expires_at:
                raise QuoteInvalidated("Director approval expired before reservation.")
            row = self.ledger._insert_reservation(cx, q, self.attempt_id, cap, self._permit.credential_version,
                                                  _MODEL, now, director_binding=self.approval.fingerprint)
            self._current(cx)  # A late revocation rolls back both the reservation and its audit.
            return row

    def _held(self, cx, *, claimed=False, opened=False):
        row = self.ledger._row(cx, self.attempt_id)
        q, cap = self.quote, self.approval.approved_cents
        expected = dict(run_id=q.run_id, revision_id=q.revision_id, request_digest=q.request_digest,
                        quote_digest=q.digest, quote_json=canonical(asdict(q)), provider_model=_MODEL,
                        credential_version=self._permit.credential_version, authorized_cents=cap,
                        run_cap_cents=cap, ceiling=cap, state="dispatching" if claimed else "prepared", disposition="reserved",
                        receipt_ref=None, billing_at=None, version=0)
        if (any(row[k] != v for k, v in expected.items()) or self.ledger._graph_run(cx, row)
                or self.ledger._has_plan(cx, row["run_id"])):
            raise Conflict("Director reservation is not available for this permit.")
        events = cx.execute("SELECT action,evidence_ref,before_json,after_json FROM v3_spend_events "
                            "WHERE attempt_id=? ORDER BY id LIMIT 5", (self.attempt_id,))
        held = canonical({**self.ledger._public(row), "state": "prepared"})
        expected_events = [("reserve", None, "{}", held), ("director_bound", self.approval.fingerprint, held, held)]
        if claimed:
            expected_events.append(("dispatch", None, held, canonical(self.ledger._public(row))))
        if opened:
            if not claimed:
                raise Conflict("An opening requires a committed Director claim.")
            dispatching = canonical(self.ledger._public(row))
            expected_events.append(("director_opening", self.approval.fingerprint, dispatching, dispatching))
        if [tuple(e) for e in events] != expected_events:
            raise Conflict("Director permit is unavailable or already consumed.")
        return row

    def _authorize(self, *, claim):
        with self._guard(), self.journal.store.tx() as cx:
            row = self._held(cx)
            cx.execute("SAVEPOINT director_intent")
            try:
                self._current(cx)
                if claim:
                    self.store.check_budget(cx, row["run_id"], row["run_cap_cents"], 0)
                    self.ledger._commit_intent(cx, row, director_binding=self.approval.fingerprint)
                    self._current(cx)
            except QuoteInvalidated:
                # Persist the refusal even if the clock or terms later revert.
                cx.execute("ROLLBACK TO director_intent")
                held = self.ledger._public(row)
                self.ledger._event(cx, self.attempt_id, "director_invalidated", "service",
                                   "Original authority no longer current", None, held, held)
                return False
            finally:
                cx.execute("RELEASE director_intent")
            return True

    def _issue(self, scope, fingerprint, operation):
        if (scope == self.scope and fingerprint == self.quote.request_digest
                and operation == "create" and self._authorize(claim=False)):
            return self._permit
        return None

    def _claim(self, permit):
        return permit is self._permit and self._authorize(claim=True)

    def _before_open(self):
        """Last local cutoff, not atomic revocation of an in-flight HTTP request."""
        with self._guard(), self.journal.store.tx() as cx:
            row = self._held(cx, claimed=True)
            self.store.check_budget(cx, row["run_id"], row["run_cap_cents"], 0)
            held = self.ledger._public(row)
            self.ledger._event(cx, self.attempt_id, "director_opening", "service",
                               "Final local observation, not proof of network I/O",
                               self.approval.fingerprint, held, held)
            self._current(cx)
        return True

    def exchange(self, request, *, transport):
        """Bind private callbacks and the last observation together for one call.

        Only borrow an explicit opener and pin resolver. Never mutate a caller's
        transport, delegate to its request method or allow a default opener.
        """
        if (type(transport) is not ControlledHTTPTransport or transport.enabled is not True
                or transport.scope != self.scope or transport.permit_issuer is not None
                or transport.claim_permit is not None or not callable(transport.credential_resolver)):
            raise HTTPTransportError("DISPATCH_AUTHORITY_REQUIRED")
        delegated_open = _observe(getattr, transport.opener, "open", None)
        if not callable(delegated_open):
            raise HTTPTransportError("INVALID_OPENER")
        claimed = opened = False

        def claim(permit):
            nonlocal claimed
            claimed = self._claim(permit)
            return claimed

        class GuardedOpener:
            @staticmethod
            def open(wire, *, timeout):
                nonlocal opened
                started = time.monotonic()
                if not claimed or opened or _observe(self._before_open) is not True:
                    raise HTTPTransportError("PERMIT_CLAIM_REFUSED")
                if not self.quote.created_at <= time.time() < self.quote.expires_at:
                    raise HTTPTransportError("PERMIT_MISMATCH_OR_EXPIRED")
                remaining = timeout - (time.monotonic() - started)
                if not 0 < remaining <= timeout:
                    raise HTTPTransportError("TRANSPORT_DEADLINE")
                opened = True
                return delegated_open(wire, timeout=remaining)

        bound = ControlledHTTPTransport(enabled=transport.enabled, scope=self.scope, permit_issuer=self._issue,
                                        claim_permit=claim, credential_resolver=transport.credential_resolver,
                                        opener=GuardedOpener())
        try:
            return bound.request(request)
        except Exception as exc:
            code = "HTTP_OUTCOME_UNKNOWN" if opened else "LOCAL_TRANSPORT_REFUSAL"
            if type(exc) is HTTPTransportError and type(getattr(exc, "code", None)) is str:
                code = exc.code
        # Outside the handler: discard private exception chains. The shared
        # transport counts entering our guard as a send; only the delegate
        # can have actually sent. Either way a committed claim stays consumed.
        if claimed:
            self._outcome(None)
        raise HTTPTransportError(code, may_have_been_sent=opened)

    def _outcome(self, receipt_ref):
        # Never retry an ambiguous write. A failed write leaves the durable
        # claim consumed, even if uncertainty itself could not be persisted.
        row = _observe(self.ledger._record_outcome, self.attempt_id,
                       state="accepted" if receipt_ref else "uncertain", receipt_ref=receipt_ref,
                       director_binding=self.approval.fingerprint)
        if row is _UNAVAILABLE:
            raise Conflict("Director outcome unavailable. Retain the hold; do not retry.")
        return row

    def _receipt_ref(self):
        receipt = self._retained_receipt() if self._retained_receipt is not None else None
        if receipt is None:
            return None
        if (type(receipt) is not RetainedReceipt
                or any(type(v) is not str for v in (receipt.attempt_id, receipt.request_digest,
                                                    receipt.approval_digest, receipt.receipt_sha256))
                or receipt.attempt_id != self.attempt_id or receipt.request_digest != self.quote.request_digest
                or receipt.approval_digest != self.approval.fingerprint
                or not re.fullmatch("[0-9a-f]{64}", receipt.receipt_sha256)):
            return _UNAVAILABLE
        return "sha256:" + receipt.receipt_sha256

    def record(self):
        """No receipt argument: only the independently trusted custody reader can attest acceptance.

        The reader must verify a retained provider effect, never infer one
        from a permit or intent. No live reader is implemented or registered.
        Missing evidence means uncertainty, not settlement or plan approval.
        """
        receipt_ref = _observe(self._receipt_ref)
        if receipt_ref is _UNAVAILABLE:
            self._outcome(None)
            raise Conflict("Director receipt unavailable. Retain the hold; do not retry.")
        return self._outcome(receipt_ref)

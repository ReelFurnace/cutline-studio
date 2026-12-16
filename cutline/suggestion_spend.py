"""Bind a managed Topic Suggestion to the existing account-wide spend ledger."""
from contextlib import nullcontext
import re
import time
from uuid import uuid4

from .db import Conflict
from .v3.costing import BudgetLedger, CATEGORIES, Charge, Quote, Tariff, digest

PREFIX = "suggestion:"
REVISION = "suggestion-generate-content.v1"


class SuggestionSpend:
    def __init__(self, store, rate_scope, *, fixture_sender_authority=None):
        ws = getattr(store, "workspace_id", None)
        if not ws:
            raise Conflict("Open the authenticated workspace before starting a suggestion.")
        if rate_scope.startswith("account/"):
            account = rate_scope.split("/", 1)[1]
            account = "owner" if account == "legacy" else account
        elif rate_scope == ws:
            account = "owner"
        else:
            raise Conflict("Suggestion audience scope does not match the workspace.")
        self.fixture_sender_authority = fixture_sender_authority
        self.ledger = BudgetLedger(store, f"{account}/{ws}")

    def reserve(self, estimate, *, model, pin, prompt, config, instruction):
        if self.fixture_sender_authority is not None and not model.startswith("fixture-"):
            raise Conflict("The isolated sender fixture cannot use a real provider model.")
        self.attempt = PREFIX + uuid4().hex
        now = int(time.time())
        request = {"model": model, "route": "v1beta/models:generateContent",
                   "contents": [{"parts": [{"text": prompt}]}], "generationConfig": config,
                   "systemInstruction": {"parts": [{"text": instruction}]}, "timeout_seconds": 45}
        tariff = Tariff("legacy-suggestion-estimate", REVISION, "request", estimate*10_000,
                        evidence_ref="service:existing-local-estimate-not-provider-price")
        quote = Quote(self.ledger.scope, self.attempt, REVISION, digest(request), REVISION,
                      (Charge("text", "planning", tariff, 1, 1, 1),),
                      tuple((c, "Not purchased by the text-only suggestion.") for c in sorted(CATEGORIES-{"planning"})),
                      now, now+60)
        self.ledger.reserve(quote, attempt_id=self.attempt, approved_cents=estimate,
                            run_cap_cents=estimate, credential_version=pin, provider_model=model)
        if self.fixture_sender_authority is None and not self.ledger.mark_dispatching(self.attempt):
            raise Conflict("The suggestion request was not started again.")
        return self.attempt

    def sending(self):
        if self.fixture_sender_authority is None:
            return nullcontext()
        return self.fixture_sender_authority.sending(self.ledger, self.attempt)

    def outcome(self, observed, receipt=None):
        # The synchronous API provides at most a response correlation ID,
        # never bill or proof of non-charge. Hash it before durable storage.
        ref = ("gemini-response:" + digest(receipt)) if (type(receipt) is str
               and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", receipt)) else None
        ledger = self.ledger
        with ledger.store._budget_guard(), ledger.store.tx() as cx:
            row = ledger._row(cx, self.attempt)
            if row["state"] != "dispatching":
                raise Conflict("The suggestion attempt no longer accepts an outcome.")
            state = "accepted" if ref and observed else "uncertain"
            disposition = "exposure" if observed else "reserved"
            cx.execute("UPDATE v3_spend_reservations SET state=?,receipt_ref=?,disposition=?,"
                       "version=version+1,updated=unixepoch() WHERE attempt_id=?",
                       (state, ref, disposition, self.attempt))
            ledger._event(cx, self.attempt, "response_observed" if observed else "uncertain", "service",
                          "Synchronous response observed; recorded amount is a local estimate." if observed
                          else "Provider outcome unknown; original reservation retained.",
                          ref, ledger._public(row), ledger._public(ledger._row(cx, self.attempt)))

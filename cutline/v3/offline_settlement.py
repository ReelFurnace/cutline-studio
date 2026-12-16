from dataclasses import asdict, dataclass
import hmac
import json
import re
import time
from types import MappingProxyType

from cutline.db import Conflict
from .costing import BudgetLedger, digest

_BINDING = ("scope", "attempt_id", "run_id", "revision_id", "request_digest",
            "quote_digest", "credential_version", "provider_model", "receipt_ref")

@dataclass(frozen=True)
class FixtureObservation:
    scope: str
    kind: str
    digest: str

@dataclass(frozen=True)
class FixtureLateEvidence:
    scope: str
    attempt_id: str
    request_digest: str
    credential_version: str
    kind: str
    digest: str
    expires_at: int

@dataclass(frozen=True)
class FixtureEvidence:
    evidence_id: str
    binding: tuple
    kind: str
    amount_cents: int
    billing_at: int | None
    reason: str
    minimum_version: int = 0  # trusted external fixture checkpoint, never inferred
    observation: FixtureObservation | None = None
    late_evidence: FixtureLateEvidence | None = None

class OfflineSettlement:
    """Explicitly injected into a disposable, authenticated operator surface.

    The evidence catalog is service-owned fixture input, not writable by HTTP.
    This class is never composed into the normal server integration. Evidence
    and public output omit raw invoices, keys, provider bodies and receipt IDs.
    """
    def __init__(self, ledger, *, actor, evidence, preview_key):
        self.ledger = ledger
        self.actor = actor
        if type(preview_key) is not bytes or len(preview_key) < 32:
            raise ValueError("An isolated preview signing secret is required.")
        self.preview_key = preview_key
        items = tuple(evidence)
        self.evidence = MappingProxyType({item.evidence_id: item for item in items})
        if len(items) != len(self.evidence):
            raise ValueError("Evidence IDs must be unique.")

    @staticmethod
    def binding(row):
        return tuple(row[key] for key in _BINDING)

    @staticmethod
    def _fixture_attempt(row):
        return row["attempt_id"].startswith(("fixture:", "suggestion:")) and row["provider_model"].startswith("fixture-")

    def _match(self, row, item):
        self.ledger._check_namespace(row["attempt_id"], row["run_id"])
        if (not self._fixture_attempt(row)
                or row["scope"] != self.ledger.scope
                or self.binding(row) != item.binding):
            raise Conflict("Verified fixture evidence is unavailable for this attempt.")
        settlement = item.kind in ("confirmed_charge", "confirmed_no_charge", "correction")
        if settlement and not row["receipt_ref"]:
            late = item.late_evidence
            # Only a trusted synthetic proof can attribute a receipt-less
            # suggestion; an absent result is not evidence. Do not manufacture
            # a receipt or change the immutable original request identity.
            if (not row["attempt_id"].startswith("suggestion:")
                    or row["state"] not in ("uncertain", "settled", "released", "corrected")
                    or type(late) is not FixtureLateEvidence
                    or (late.scope, late.attempt_id, late.request_digest, late.credential_version, late.kind)
                    != (row["scope"], row["attempt_id"], row["request_digest"], row["credential_version"], item.kind)
                    or type(late.digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", late.digest)
                    or type(late.expires_at) is not int or late.expires_at <= int(time.time())):
                raise Conflict("Verified unexpired evidence must identify the exact original attempt.")
        elif item.late_evidence is not None:
            raise Conflict("Receipt-less proof is not applicable to this spending decision.")
        if item.kind not in ("confirmed_charge", "confirmed_no_charge", "correction",
                            "proven_not_dispatched", "continued_hold", "discrepancy_hold"):
            raise Conflict("Unsupported verified evidence.")
        if item.kind == "discrepancy_hold":
            observed = item.observation
            if (type(observed) is not FixtureObservation or observed.scope != self.ledger.scope
                    or observed.kind not in ("untracked_receipt", "duplicate_receipt")
                    or type(observed.digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", observed.digest)):
                raise Conflict("The verified receipt observation is unavailable within this account.")
        elif item.observation is not None:
            raise Conflict("A receipt observation cannot justify a settlement.")


    def _evidence(self, evidence_id):
        if type(evidence_id) is not str or evidence_id not in self.evidence:
            raise Conflict("Verified fixture evidence is unavailable.")
        return self.evidence[evidence_id]

    @staticmethod
    def _before(row):
        fields = ("state", "ceiling", "authorized_cents", "run_cap_cents", "disposition",
                  "billing_at", "version", "created", "updated")
        return digest(tuple(row.get(name) for name in fields))

    @staticmethod
    def _checkpoint(row, item):
        if type(item.minimum_version) is not int or item.minimum_version < 0 or row["version"] < item.minimum_version:
            raise Conflict("The trusted lookup observed a newer settlement. Keep this restored attempt held.")

    def _preview_digest(self, item, version, before):
        payload = digest(("fixture-spending-preview.v2", self.actor, asdict(item), version, before))
        return hmac.digest(self.preview_key, payload.encode("ascii"), "sha256").hex()

    def preview(self, attempt, evidence_id):
        item = self._evidence(evidence_id)
        with self.ledger.store.tx(False) as cx:
            row = self.ledger._row(cx, attempt)
            self._match(row, item)
            self._checkpoint(row, item)
            if item.kind == "proven_not_dispatched" and row["state"] != "prepared":
                raise Conflict("A recorded intent cannot be proven unsent.")
            if item.kind == "continued_hold" and row["disposition"] != "reserved":
                raise Conflict("Only a retained reservation may stay held.")
            if row["state"] in ("settled", "released", "corrected") and item.kind not in ("correction", "discrepancy_hold"):
                raise Conflict("An audited correction is required.")
            version = row["version"]
            before = self._before(row)
            return {"version": version, "before_digest": before,
                    "preview_digest": self._preview_digest(item, version, before),
                    "evidence_id": evidence_id, "kind": item.kind,
                    "previous_cents": row["ceiling"],
                    "proposed_cents": row["ceiling"] if item.kind in ("continued_hold", "discrepancy_hold") else item.amount_cents,
                    "billing_at": item.billing_at, "reason": item.reason}

    def commit(self, attempt, evidence_id, version, before, token):
        item = self._evidence(evidence_id)
        if (type(version) is not int or version < 0 or type(token) is not str or len(token) != 64
                or type(before) is not str or len(before) != 64 or not before.isascii()
                or not token.isascii() or not hmac.compare_digest(token, self._preview_digest(item, version, before))):
            raise Conflict("An exact current preview is required.")
        def verify(row):
            self._match(row, item)
            self._checkpoint(row, item)

        def verify_before(row):
            if self._before(row) != before:
                raise Conflict("The spending snapshot changed. Preview verified evidence again.")

        reference = "verified:" + digest((asdict(item), before, token))
        if item.observation is not None:
            reference += ":" + item.observation.digest
        if item.late_evidence is not None:
            reference += ":" + item.late_evidence.digest
        return self.ledger._reconcile(attempt, evidence_id=evidence_id, kind=item.kind,
            amount_cents=item.amount_cents, actor=self.actor, reason=item.reason,
            evidence_ref=reference, billing_at=item.billing_at, expected_version=version,
            locked_verify=verify, locked_before=verify_before)

    def audit(self, attempt):
        with self.ledger.store.tx(False) as cx:
            row = self.ledger._row(cx, attempt)
            if not self._fixture_attempt(row):
                raise Conflict("Fixture attempt unavailable.")
            self.ledger._check_namespace(row["attempt_id"], row["run_id"])
            events = cx.execute("SELECT action,actor,reason,created,before_json,after_json,evidence_ref FROM "
                                "v3_spend_events WHERE attempt_id=? ORDER BY id", (attempt,))
            actions = {"reserve","dispatch","accepted","uncertain","response_observed","sender_interrupted","confirmed_charge","correction",
                       "confirmed_no_charge","proven_not_dispatched","continued_hold","discrepancy_hold"}
            states = {"prepared","dispatching","accepted","uncertain","settled","released","corrected"}
            def financial(raw):
                v=json.loads(raw)
                if type(v) is not dict:
                    return {}
                out = {k:v[k] for k in ("ceiling","billing_at","version")
                       if type(v.get(k)) is int and 0 <= v[k] <= 10**12}
                if type(v.get("state")) is str and v["state"] in states:
                    out["state"] = v["state"]
                if v.get("disposition") in ("reserved","exposure"):
                    out["disposition"] = v["disposition"]
                return out
            return {"attempt_id": attempt, "state": row["state"], "billing_at": row["billing_at"],
                    "events": [{"action": e[0] if e[0] in actions else "historical",
                                "actor": "fixture-operator" if e[1] == self.actor else "service",
                                "reason": "Verified synthetic evidence recorded." if e[0] in actions - {"reserve","dispatch","accepted","uncertain","response_observed","sender_interrupted"} else "Historical spending event.",
                                "created": e[3] if type(e[3]) is int and 0<=e[3]<=10**12 else None,
                                "before": financial(e[4]), "after": financial(e[5]),
                                "evidence": e[6] if type(e[6]) is str and re.fullmatch(r"verified:[0-9a-f]{64}(?::[0-9a-f]{64})?",e[6]) else None} for e in events]}

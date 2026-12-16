"""Versioned, integer arithmetic quotes and auditable account-wide reservations.

Rates and bounded usage come from the service's pinned registry/request builder,
never from a model's claim that a request is free. A quote is not a dispatch
permit. The ledger records the intent before the caller may contact a provider.
Uncertain attempts retain their entire reservation across billing windows.
"""

from contextlib import ExitStack
from dataclasses import asdict, dataclass
import hashlib
import json
import re
import sqlite3
import time

from cutline.db import Conflict
from . import asset_history


CATEGORIES = frozenset(("planning", "narration", "references", "video",
                        "video_inputs", "quality_review", "retry_headroom",
                        "rendering", "storage", "export"))
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,199}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_MAX = 10**12
DIRECTOR_NAMESPACE = "director-prism-v1:"
OMNI_WORKER_FIXTURE_NAMESPACE = "omni-worker:v1:"
_WORKER_SEND_EVENTS = ("worker_send_started", "worker_send_closed")
_WORKER_CANCEL_EVENTS = ("worker_cancel_started", "worker_cancel_closed")


def _identity(value, label):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"Invalid {label}.")
    return value


def _integer(value, label, *, minimum=0, maximum=_MAX):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"Invalid {label}.")
    return value


def _digest(value, label):
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError(f"Invalid {label}.")
    return value


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class Tariff:
    tariff_id: str
    revision: str
    unit: str
    price_microusd: int
    units_per_price: int = 1
    increment: int = 1
    minimum_units: int = 0
    evidence_ref: str = ""

    def __post_init__(self):
        for name in ("tariff_id", "revision", "unit", "evidence_ref"):
            _identity(getattr(self, name), name)
        _integer(self.price_microusd, "unit price")
        _integer(self.units_per_price, "price denominator", minimum=1)
        _integer(self.increment, "billing increment", minimum=1)
        _integer(self.minimum_units, "minimum billable quantity")

    def amount(self, quantity):
        _integer(quantity, "usage quantity")
        # Apply the minimum before rounding so an unaligned minimum cannot
        # produce a billable quantity outside the tariff's increment grid.
        bounded = max(quantity, self.minimum_units)
        units = ((bounded + self.increment - 1) // self.increment) * self.increment
        numerator = units * self.price_microusd
        return (numerator + self.units_per_price - 1) // self.units_per_price


@dataclass(frozen=True)
class Charge:
    item_id: str
    category: str
    tariff: Tariff | None
    minimum_quantity: int | None
    expected_quantity: int | None
    maximum_quantity: int | None

    def __post_init__(self):
        _identity(self.item_id, "quote item")
        if self.category not in CATEGORIES:
            raise ValueError("Unknown cost category.")
        if self.tariff is not None and not isinstance(self.tariff, Tariff):
            raise ValueError("A pinned tariff is required.")
        quantities = (self.minimum_quantity, self.expected_quantity, self.maximum_quantity)
        for value in quantities:
            if value is not None:
                _integer(value, "usage bound")
        known = [value for value in quantities if value is not None]
        if known != sorted(known):
            raise ValueError("Usage bounds must be ordered.")


@dataclass(frozen=True)
class Quote:
    scope: str
    run_id: str
    revision_id: str
    request_digest: str
    registry_revision: str
    charges: tuple[Charge, ...]
    not_applicable: tuple[tuple[str, str], ...]
    created_at: int
    expires_at: int

    def __post_init__(self):
        for name in ("scope", "run_id", "revision_id", "registry_revision"):
            _identity(getattr(self, name), name)
        _digest(self.request_digest, "request digest")
        _integer(self.created_at, "quote creation")
        _integer(self.expires_at, "quote expiry")
        if not self.created_at < self.expires_at <= self.created_at + 86400:
            raise ValueError("A quote must expire within one day.")
        if (type(self.charges) is not tuple or not 1 <= len(self.charges) <= 256
                or any(not isinstance(x, Charge) for x in self.charges)
                or len({x.item_id for x in self.charges}) != len(self.charges)):
            raise ValueError("Quote items must be unique immutable records.")
        if type(self.not_applicable) is not tuple:
            raise ValueError("Excluded categories require immutable explanations.")
        omitted = set()
        used = {x.category for x in self.charges}
        for pair in self.not_applicable:
            if type(pair) is not tuple or len(pair) != 2:
                raise ValueError("Excluded categories require a reason.")
            category, reason = pair
            if category not in CATEGORIES or category in omitted or category in used:
                raise ValueError("Excluded categories must be unique and unused.")
            if not isinstance(reason, str) or not 4 <= len(reason) <= 300:
                raise ValueError("Excluded categories require a bounded explanation.")
            omitted.add(category)

    @property
    def missing(self):
        covered = {x.category for x in self.charges} | {x[0] for x in self.not_applicable}
        unknown = {x.category for x in self.charges
                   if x.tariff is None or x.maximum_quantity is None}
        return tuple(sorted((CATEGORIES - covered) | unknown))

    @property
    def complete(self):
        return not self.missing

    def amount(self, field):
        if field not in ("minimum_quantity", "expected_quantity", "maximum_quantity"):
            raise ValueError("Unknown quote total.")
        values = []
        for charge in self.charges:
            quantity = getattr(charge, field)
            if charge.tariff is None or quantity is None:
                return None
            values.append(charge.tariff.amount(quantity))
        if set(CATEGORIES) != ({x.category for x in self.charges} | {x[0] for x in self.not_applicable}):
            return None
        return sum(values)

    @property
    def ceiling_cents(self):
        maximum = self.amount("maximum_quantity")
        return None if maximum is None else (maximum + 9999) // 10000

    @property
    def digest(self):
        return digest(asdict(self))

    def public(self):
        return {"quote_digest": self.digest, "revision_id": self.revision_id,
                "registry_revision": self.registry_revision,
                "lower_bound_microusd": self.amount("minimum_quantity"),
                "estimated_microusd": self.amount("expected_quantity"),
                "maximum_microusd": self.amount("maximum_quantity"),
                "ceiling_cents": self.ceiling_cents, "complete": self.complete,
                "missing_categories": list(self.missing), "expires_at": self.expires_at,
                "is_reservation": False, "authorizes_dispatch": False}


class QuoteInvalidated(Conflict):
    """The quote itself is no longer valid, not a temporary inability to spend."""


class GraphDispatchBlocked(Conflict):
    code = "GRAPH_DISPATCH_BLOCKED"


class DispatchSnapshotChanged(Conflict):
    code = "PREPARED_DISPATCH_BUSY"


class _StaleRead(Exception):
    """No write occurred. Retrying this SQLite snapshot cannot repeat I/O."""


class BudgetLedger:
    """Uses the same account lock and exposure view as existing paid dispatch.

    The service must construct this with its authenticated workspace scope. No
    public endpoint accepts a scope, tariff, credential pin or settled amount
    supplied by model output. Reconciliation is a distinct operator operation.
    """

    def __init__(self, store, scope):
        self.store = store
        self.scope = _identity(scope, "workspace scope")

    @staticmethod
    def _event(cx, attempt, action, actor, reason, evidence, before, after):
        cx.execute("INSERT INTO v3_spend_events(attempt_id,action,actor,reason,evidence_ref,"
                   "before_json,after_json) VALUES (?,?,?,?,?,?,?)",
                   (attempt, action, actor, reason, evidence, canonical(before), canonical(after)))

    def _row(self, cx, attempt):
        row = cx.execute("SELECT * FROM v3_spend_reservations WHERE attempt_id=? AND scope=?",
                         (attempt, self.scope)).fetchone()
        if row is None:
            raise Conflict("The spending attempt is unavailable in this workspace.")
        return dict(row)

    @staticmethod
    def _check_namespace(attempt_id, run_id, director_binding=None):
        """All mutation paths, including idempotent replays, respect the same ownership."""
        attempt, run = (v.startswith(DIRECTOR_NAMESPACE) for v in (attempt_id, run_id))
        if attempt != run or attempt != (director_binding is not None):
            raise Conflict("A protected Director request cannot use a generic spending operation.")
        if director_binding is not None:
            _digest(director_binding, "Director binding")

    def reserve(self, quote, *, attempt_id, approved_cents, run_cap_cents,
                credential_version, provider_model, now=None):
        if not isinstance(quote, Quote) or quote.scope != self.scope:
            raise Conflict("The quote belongs to another workspace.")
        _identity(attempt_id, "attempt identifier")
        self._check_namespace(attempt_id, quote.run_id)
        _identity(credential_version, "credential version")
        _identity(provider_model, "provider model")
        maximum = quote.ceiling_cents
        if not quote.complete or maximum is None or maximum <= 0:
            raise Conflict("This request has no complete paid quote.")
        _integer(approved_cents, "approved ceiling", minimum=1, maximum=1000000)
        _integer(run_cap_cents, "run ceiling", minimum=1, maximum=1000000)
        now = int(time.time()) if now is None else _integer(now, "current time")
        if approved_cents != maximum or approved_cents > run_cap_cents:
            raise Conflict("Approval must match the exact quoted maximum within the run cap.")
        with self.store._budget_guard(), self.store.tx() as cx:
            existing = cx.execute("SELECT * FROM v3_spend_reservations WHERE attempt_id=?", (attempt_id,)).fetchone()
            if existing is not None:
                row = dict(existing)
                self._check_namespace(row["attempt_id"], row["run_id"])
                identity = (row["scope"], row["quote_digest"], row["credential_version"],
                            row["provider_model"], row["authorized_cents"], row["run_cap_cents"])
                if identity != (self.scope, quote.digest, credential_version, provider_model,
                                 approved_cents, run_cap_cents):
                    raise Conflict("This attempt identifier is bound to another request.")
                return self._public(row)
            if not quote.created_at <= now < quote.expires_at:
                raise Conflict("The quote is stale. Review a new quote before dispatch.")
            if self._has_plan(cx, quote.run_id):
                raise Conflict("A plan reservation cannot be extended by a standalone purchase.")
            previous_cap = cx.execute("SELECT run_cap_cents FROM v3_spend_reservations "
                                      "WHERE scope=? AND run_id=? LIMIT 1", (self.scope, quote.run_id)).fetchone()
            if previous_cap is not None and previous_cap[0] != run_cap_cents:
                raise Conflict("A request cannot silently change the run's authorized envelope.")
            self.store.check_budget(cx, quote.run_id, run_cap_cents, maximum)
            return self._insert_reservation(cx, quote, attempt_id, run_cap_cents,
                                            credential_version, provider_model, now)

    def _insert_reservation(self, cx, quote, attempt_id, run_cap_cents, credential_version,
                            provider_model, now, *, director_binding=None):
        """Internal only: within a validated, budget-checked account transaction."""
        self._check_namespace(attempt_id, quote.run_id, director_binding)
        maximum = quote.ceiling_cents
        cx.execute("INSERT INTO v3_spend_reservations(attempt_id,scope,run_id,revision_id,"
                   "request_digest,quote_digest,quote_json,credential_version,provider_model,"
                   "authorized_cents,run_cap_cents,ceiling,state,disposition,created) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'prepared','reserved',?)",
                   (attempt_id, self.scope, quote.run_id, quote.revision_id, quote.request_digest,
                    quote.digest, canonical(asdict(quote)), credential_version, provider_model,
                    maximum, run_cap_cents, maximum, now))
        row = self._row(cx, attempt_id)
        self._event(cx, attempt_id, "reserve", "service", "Exact request maximum reserved", None, {}, self._public(row))
        if director_binding is not None:
            self._event(cx, attempt_id, "director_bound", "service", "One reviewed Director request",
                        director_binding, self._public(row), self._public(row))
        return self._public(row)

    @staticmethod
    def _has_plan(cx, run_id):
        # Use the immutable run event, not an attempt prefix that could predate this version.
        return (cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v3_events'").fetchone()
                and cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='plan_reserved' LIMIT 1",
                               (run_id,)).fetchone())

    @staticmethod
    def _graph_run(cx, row):
        if not asset_history.existing_graph(cx):
            return None
        return cx.execute("SELECT state,cancel_requested,revision_id FROM v3_runs WHERE id=?",
                          (row["run_id"],)).fetchone()

    def _check_graph_dispatch(self, cx, row, run):
        scope = cx.execute(
            "SELECT account_id,workspace_id FROM v3_workspace WHERE singleton=1").fetchone()
        if (scope is None or "/".join(scope) != self.scope
                or run["revision_id"] != row["revision_id"]
                or run["state"] == "cancelled" or run["cancel_requested"]
                or cx.execute("SELECT 1 FROM v3_events WHERE run_id=? "
                              "AND kind='cancel_requested' LIMIT 1", (row["run_id"],)).fetchone()):
            raise GraphDispatchBlocked("This execution cannot start another provider request. "
                                       "The original spending reservation is retained.")

    def _require_binding(self, cx, row, director_binding):
        self._check_namespace(row["attempt_id"], row["run_id"], director_binding)
        if director_binding is not None:
            bindings = cx.execute("SELECT evidence_ref FROM v3_spend_events WHERE attempt_id=? "
                                  "AND action='director_bound' LIMIT 2", (row["attempt_id"],)).fetchall()
            if [r[0] for r in bindings] != [director_binding]:
                raise Conflict("A Director attempt requires the original one-use authority.")

    def _commit_intent(self, cx, row, *, upgrade=False, director_binding=None):
        self._require_binding(cx, row, director_binding)
        if int(time.time()) >= json.loads(row["quote_json"])["expires_at"]:
            raise QuoteInvalidated("The prepared quote expired before dispatch; reconcile its unsent reservation.")
        try:
            cx.execute("UPDATE v3_spend_reservations SET state='dispatching',updated=unixepoch() "
                       "WHERE attempt_id=?", (row["attempt_id"],))
        except sqlite3.OperationalError as error:
            # Catch only the FIRST write. Never retry a commit, event or provider.
            if upgrade and getattr(error, "sqlite_errorcode", None) in (
                    sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY_SNAPSHOT):
                raise _StaleRead from None
            raise
        self.store.check_account_budget(cx, 0)  # Any refusal rolls the intent back.
        self._event(cx, row["attempt_id"], "dispatch", "service", "Intent committed before provider I/O",
                    None, self._public(row), {**self._public(row), "state": "dispatching"})
        return True

    def mark_dispatching(self, attempt_id):
        """One committed winner may dispatch. Local resume never buys a new request."""
        for _ in range(3):
            try:
                # A WAL reader does not own the writer lock. Scan immutable graph
                # history outside the shared account lock; promote this same
                # snapshot to a writer only after acquiring that lock. Exit order
                # keeps the account lock until after the commit/rollback.
                with ExitStack() as guards, self.store.tx(False) as cx:
                    row = self._row(cx, attempt_id)
                    self._check_namespace(row["attempt_id"], row["run_id"])
                    if row["state"] != "prepared":
                        return False
                    run = self._graph_run(cx, row)
                    if run is not None:
                        if self._has_plan(cx, row["run_id"]):
                            raise Conflict("A plan attempt requires a matching worker claim.")
                        if cx.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                            raise GraphDispatchBlocked("Graph spending requires a WAL workspace. "
                                                       "The original reservation is retained.")
                        self._check_graph_dispatch(cx, row, run)
                        guards.enter_context(self.store._budget_guard())
                        return self._commit_intent(cx, row, upgrade=True)
                # Preserve standalone ledger semantics, including non-WAL stores.
                # A graph installed after the first read needs its own fresh check.
                with self.store._budget_guard(), self.store.tx() as cx:
                    row = self._row(cx, attempt_id)
                    self._check_namespace(row["attempt_id"], row["run_id"])
                    if row["state"] != "prepared":
                        return False
                    if self._graph_run(cx, row) is None:
                        return self._commit_intent(cx, row)
            except _StaleRead:
                continue
        # Another caller may have won this very attempt on our final stale
        # read. Never report global non-dispatch or return a second grant.
        with self.store.tx(False) as cx:
            row = self._row(cx, attempt_id)
            self._check_namespace(row["attempt_id"], row["run_id"])
            if row["state"] != "prepared":
                return False
        raise DispatchSnapshotChanged("This call did not dispatch. Recheck the original prepared "
                                      "attempt; do not buy a replacement.")

    def record_outcome(self, attempt_id, *, state, receipt_ref=None):
        return self._record_outcome(attempt_id, state=state, receipt_ref=receipt_ref)

    def _record_outcome(self, attempt_id, *, state, receipt_ref, director_binding=None):
        if state not in ("accepted", "uncertain"):
            raise ValueError("Only accepted or uncertain provider outcomes are supported here.")
        if receipt_ref is not None:
            _identity(receipt_ref, "redacted receipt reference")
        if state == "accepted" and receipt_ref is None:
            raise ValueError("An accepted operation needs a durable receipt reference.")
        with self.store._budget_guard(), self.store.tx() as cx:
            row = self._row(cx, attempt_id)
            self._require_binding(cx, row, director_binding)
            if director_binding is not None and receipt_ref is not None:
                opening = cx.execute("SELECT evidence_ref FROM v3_spend_events WHERE attempt_id=? "
                                     "AND action='director_opening' LIMIT 2", (attempt_id,)).fetchall()
                if [r[0] for r in opening] != [director_binding] or not re.fullmatch("sha256:[0-9a-f]{64}", receipt_ref):
                    raise Conflict("Director outcomes require matching opening and redacted receipt evidence.")
            if row["state"] == state and row["receipt_ref"] == receipt_ref:
                return self._public(row)
            if row["state"] not in ("dispatching", "uncertain"):
                raise Conflict("This outcome cannot replace the stored spending state.")
            if row["receipt_ref"] is not None and row["receipt_ref"] != receipt_ref:
                raise Conflict("The accepted operation identifier cannot be replaced.")
            cx.execute("UPDATE v3_spend_reservations SET state=?,receipt_ref=?,updated=unixepoch() "
                       "WHERE attempt_id=?", (state, receipt_ref, attempt_id))
            updated = self._row(cx, attempt_id)
            self._event(cx, attempt_id, state, "service", "Provider outcome retained without releasing exposure",
                        receipt_ref, self._public(row), self._public(updated))
            return self._public(updated)

    @staticmethod
    def _worker_send_evidence(cx, attempt_id, *, cancellation=False):
        actions = _WORKER_CANCEL_EVENTS if cancellation else _WORKER_SEND_EVENTS
        events = cx.execute("SELECT action,evidence_ref FROM v3_spend_events WHERE attempt_id=? "
                            "AND action IN (?,?) ORDER BY id LIMIT 3",
                            (attempt_id, *actions)).fetchall()
        if not events:
            return None, False
        action, binding = events[0]
        if (action != actions[0] or not isinstance(binding, str)
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", binding)
                or (len(events) != 1 and [tuple(r) for r in events[1:]] != [(actions[1], binding)])):
            raise Conflict("The original offline submission fence needs review.")
        return binding, len(events) == 1

    def reconcile(self, attempt_id, *, evidence_id, kind, amount_cents, actor,
                  reason, evidence_ref, billing_at=None, expected_version):
        return self._reconcile(attempt_id, evidence_id=evidence_id, kind=kind,
            amount_cents=amount_cents, actor=actor, reason=reason, evidence_ref=evidence_ref,
            billing_at=billing_at, expected_version=expected_version)

    def _reconcile(self, attempt_id, *, evidence_id, kind, amount_cents, actor,
                   reason, evidence_ref, billing_at=None, expected_version, locked_verify=None, locked_before=None):
        """An authenticated operator supplies verified evidence, never a timeout.

        This method appends corrections rather than erasing the original event.
        A contradictory higher charge is recorded and puts the account on hold.
        ``expected_version`` prevents concurrent stale settlement decisions.
        """
        for value, label in ((evidence_id, "evidence identifier"), (actor, "operator"),
                             (evidence_ref, "redacted evidence reference")):
            _identity(value, label)
        _integer(amount_cents, "confirmed charge", maximum=1000000)
        _integer(expected_version, "settlement version")
        if kind not in ("confirmed_charge", "confirmed_no_charge", "proven_not_dispatched", "correction") and not (locked_verify is not None and kind in ("continued_hold", "discrepancy_hold") and amount_cents == 0 and billing_at is None):
            raise ValueError("Provider or local non-dispatch evidence is required.")
        if not isinstance(reason, str) or not 8 <= len(reason) <= 500:
            raise ValueError("A bounded explanation is required.")
        if kind in ("confirmed_no_charge", "proven_not_dispatched") and amount_cents != 0:
            raise ValueError("Non-charge evidence must release to zero.")
        if kind == "confirmed_charge" and amount_cents == 0:
            raise ValueError("Use confirmed non-charge evidence for a zero charge.")
        if amount_cents:
            _integer(billing_at, "billing timestamp", maximum=int(time.time()) + 300)
        evidence = {"kind": kind, "amount_cents": amount_cents, "actor": actor,
                    "reason": reason, "evidence_ref": evidence_ref, "billing_at": billing_at}
        with self.store._budget_guard(), self.store.tx() as cx:
            row = self._row(cx, attempt_id)
            # No protected settlement capability exists yet. Never admit a
            # release or correction via generic evidence, even on replay.
            self._check_namespace(row["attempt_id"], row["run_id"])
            if row["attempt_id"].startswith("suggestion:") and locked_verify is None:
                raise Conflict("Suggestion accounting requires verified evidence.")
            if locked_verify is not None:
                locked_verify(row)
            old_evidence = cx.execute("SELECT * FROM v3_spend_evidence WHERE evidence_id=? AND attempt_id=?",
                                      (evidence_id, attempt_id)).fetchone()
            if old_evidence is not None:
                if old_evidence["digest"] != digest(evidence):
                    raise Conflict("This evidence identifier already records a different decision.")
                return self._public(row)
            if attempt_id.startswith(OMNI_WORKER_FIXTURE_NAMESPACE) and (
                    self._worker_send_evidence(cx, attempt_id)[1]
                    or self._worker_send_evidence(cx, attempt_id, cancellation=True)[1]):
                # Never reduce the one-shot fixture reserve while its unique
                # submission or explicitly opted-in cancellation may still be running.
                raise Conflict("The original offline submission is in progress. Recheck its outcome before settling.")
            if locked_before is not None:
                locked_before(row)
            if row["version"] != expected_version:
                raise Conflict("The spending state changed. Inspect it before reconciling again.")
            if kind == "proven_not_dispatched" and row["state"] != "prepared":
                raise Conflict("A committed dispatch intent cannot be proven unsent from local absence.")
            if row["state"] in ("settled", "released", "corrected") and kind not in ("correction", "discrepancy_hold"):
                raise Conflict("Previously settled evidence requires an explicit audited correction.")
            if kind in ("continued_hold", "discrepancy_hold"):
                if kind == "continued_hold" and row["disposition"] != "reserved":
                    raise Conflict("Only a retained reservation may stay held.")
                cx.execute("INSERT INTO v3_spend_evidence VALUES (?,?,?,?)",
                           (evidence_id, attempt_id, digest(evidence), canonical(evidence)))
                cx.execute("UPDATE v3_spend_reservations SET version=version+1,updated=unixepoch() "
                           "WHERE attempt_id=?", (attempt_id,))
                if kind == "discrepancy_hold":
                    cx.execute("INSERT OR IGNORE INTO v3_spend_holds(attempt_id,reason) VALUES (?,?)",
                               (attempt_id, "Verified fixture spending discrepancy requires review"))
                updated = self._row(cx, attempt_id)
                self._event(cx, attempt_id, kind, actor, reason, evidence_ref, self._public(row), self._public(updated))
                return self._public(updated)
            state = "corrected" if kind == "correction" else "settled" if amount_cents else "released"
            cx.execute("INSERT INTO v3_spend_evidence VALUES (?,?,?,?)",
                       (evidence_id, attempt_id, digest(evidence), canonical(evidence)))
            cx.execute("UPDATE v3_spend_reservations SET ceiling=?,state=?,disposition='exposure',"
                       "billing_at=?,version=version+1,updated=unixepoch() WHERE attempt_id=?",
                       (amount_cents, state, billing_at, attempt_id))
            if amount_cents > row["authorized_cents"]:
                cx.execute("INSERT OR IGNORE INTO v3_spend_holds(attempt_id,reason) VALUES (?,?)",
                           (attempt_id, "Confirmed exposure exceeds the authorized request maximum"))
            updated = self._row(cx, attempt_id)
            self._event(cx, attempt_id, kind, actor, reason, evidence_ref, self._public(row), self._public(updated))
            return self._public(updated)

    @staticmethod
    def _public(row):
        return {key: row[key] for key in ("attempt_id", "run_id", "revision_id", "state",
                "authorized_cents", "ceiling", "disposition", "created", "billing_at", "version")}

    def inspect(self, attempt_id=None):
        with self.store.tx(False) as cx:
            if attempt_id is not None:
                row = self._row(cx, attempt_id)
                events = [dict(x) for x in cx.execute(
                    "SELECT id,action,actor,reason,evidence_ref,before_json,after_json,created "
                    "FROM v3_spend_events WHERE attempt_id=? ORDER BY id", (attempt_id,))]
                return {**self._public(row), "audit": events}
            return [self._public(dict(row)) for row in cx.execute(
                "SELECT * FROM v3_spend_reservations WHERE scope=? ORDER BY created,attempt_id",
                (self.scope,))]

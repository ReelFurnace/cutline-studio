"""Whole-plan admission for the supported **offline** V3 worker only.

No network transport, user-supplied price book or live approval endpoint.
The saved execution graph, not an externally submitted list, defines coverage.
"""
from dataclasses import asdict, dataclass
from functools import lru_cache
import json
import time

from cutline.db import Conflict, DAILY_CAP, MONTHLY_CAP
from .costing import BudgetLedger, CATEGORIES, Quote, QuoteInvalidated, Tariff, _identity, _integer, digest
from .execution import canonical, digest_json
from .quiet_join_execution import compile_ordinary_execution, quiet_join_mix_enabled
from .registry import offline_profiles
from .request_prices import Units, purchased_seconds, request_charges


@dataclass(frozen=True)
class FixtureSchedule:
    """Trusted, synthetic contract. UTF-8 bytes in; request or purchased seconds out.

    The fixture bills one *fixed* speech request regardless of measured duration.
    This is not an upper bound for Gemini TTS.
    """
    revision: str
    credential_version: str
    provider_account: str
    speech_input: Tariff
    speech_output: Tariff
    video_input: Tariff
    video_output: Tariff
    valid_from: int
    valid_until: int

    def __post_init__(self):
        _integer(self.valid_from, "tariff start")
        _integer(self.valid_until, "tariff expiry", minimum=self.valid_from + 1)
        for name in ("revision", "credential_version", "provider_account"):
            _identity(getattr(self, name), name)
        for rate, unit in ((self.speech_input, "utf8-byte"), (self.speech_output, "request"),
                           (self.video_input, "utf8-byte"), (self.video_output, "second")):
            if (not isinstance(rate, Tariff) or rate.unit != unit or rate.revision != self.revision
                    or not rate.evidence_ref.startswith("fixture:")):
                raise Conflict("An explicit versioned offline tariff is required for each component.")

    def price(self, node):
        if node.kind == "audio":
            text = node.request["audio"]["text"]
            return "fixture-speech", request_charges(
                "speech", (self.speech_input, self.speech_output),
                Units.exact(len(text.encode("utf-8"))), Units.exact(1))
        if node.kind == "video":
            text = node.request["shot"]["prompt"]
            return "fixture-motion", request_charges(
                "video", (self.video_input, self.video_output),
                Units.exact(len(text.encode("utf-8"))), Units.exact(purchased_seconds(node)))
        raise Conflict("An executable node has no verified price.")


# The application comparison deliberately uses the same rounded test case
# as #31. No price supplied by a browser, plan or provider is authoritative.
COMPARISON_FIXTURE = FixtureSchedule(
    "rounded-v1", "synthetic-pin-1", "synthetic-project",
    Tariff("input", "rounded-v1", "utf8-byte", 100_000, units_per_price=1024,
           increment=1024, evidence_ref="fixture:rounded-v1"),
    Tariff("voice", "rounded-v1", "request", 600_000, evidence_ref="fixture:rounded-v1"),
    Tariff("prompt-included", "rounded-v1", "utf8-byte", 0, evidence_ref="fixture:rounded-v1"),
    Tariff("motion", "rounded-v1", "second", 80_000, evidence_ref="fixture:rounded-v1"),
    # Static comparison fixture across the supported clock range, not Gemini terms.
    valid_from=0, valid_until=10**12)


class _AccountGap(Conflict):
    def __init__(self, label, gap):
        self.label, self.gap = label, gap
        super().__init__(f"The {label} spending limit is short by {gap} cent{'s' if gap != 1 else ''}. "
                         "Wait for account headroom, reconcile existing holds, explicitly revise the plan or cancel.")


def _editorial_identity(revision):
    """Erase only timing choices from a fresh copy; never normalize away content."""
    data = revision.manifest
    data.pop("revision_id")
    for shot in data["shots"]:
        shot["generation"].pop("duration_frames")
    for segment in data["audio"]:
        segment.pop("planned_duration_frames")
    timeline = data["timeline"]
    timeline.pop("duration_frames")
    for placement in timeline["audio"] + timeline["video"]:
        placement.pop("start_frame")
        placement.pop("duration_frames")
    return digest_json(data)


@dataclass(frozen=True)
class Purchase:
    node_id: str
    model: str
    quote: Quote

    @property
    def attempt(self):
        # Changing the price, credential, revision or request must not mint another attempt.
        return "cohort:v1:" + digest((self.quote.scope, self.quote.run_id, self.node_id))


@dataclass(frozen=True)
class Offer:
    run_id: str
    created_at: int
    run_cap_cents: int
    purchases: tuple[Purchase, ...]

    @property
    def fingerprint(self):
        return digest(asdict(self))

    @property
    def maximum_cents(self):
        # Reserve every request in independently rounded whole cents.
        return sum(p.quote.ceiling_cents for p in self.purchases)

    def public(self):
        gap = max(0, self.maximum_cents - self.run_cap_cents)
        return {"plan_digest": self.fingerprint, "run_id": self.run_id,
                "run_cap_cents": self.run_cap_cents, "maximum_cents": self.maximum_cents,
                "run_shortfall_cents": gap, "account_check": "required_at_reservation",
                "choices": ["increase_authorization", "revise_plan", "cancel"] if gap else [],
                "requests": [{"node_id": p.node_id, **p.quote.public()} for p in self.purchases],
                "provider_dispatch_authorized": False}


class PlanAdmission:
    """Service-owned schedule and authenticated workspace, never HTTP parameters."""

    def __init__(self, graph, schedule: FixtureSchedule, *, read_schedule=None):
        if type(schedule) is not FixtureSchedule or graph.legacy.account_budget is None:
            raise Conflict("An account catalog and an offline billing contract are required.")
        self.graph = graph
        self.schedule = schedule
        # The pin reconstructs original receipts. Only a trusted *current*
        # source may authorize new fixture purchases. Never default to the pin.
        self._read_schedule = read_schedule
        self.ledger = BudgetLedger(graph.legacy, f"{graph.scope.account_id}/{graph.scope.workspace_id}")

    def _require_current(self, offer):
        try:
            current = COMPARISON_FIXTURE if self._read_schedule is None else self._read_schedule()
        except Exception:
            current = None  # A failed lookup cannot mask expiry or authorize I/O.
        now = int(time.time())
        # All purchases in the verified cohort share one half-open validity window.
        if not offer.created_at <= now < offer.purchases[0].quote.expires_at:
            raise QuoteInvalidated("The plan quote is stale or expired. Review a new quote before purchasing.")
        if type(current) is not FixtureSchedule:
            raise Conflict("The current offline tariff cannot be verified.")
        if current != self.schedule:
            raise QuoteInvalidated("The offline tariff changed. Review a new quote.")
        return now

    def _build(self, revision, run_id, cap, created):
        _integer(cap, "run ceiling", minimum=1, maximum=1_000_000)
        _integer(created, "quote creation")
        # Reconstruct receipts at the original issue time. Only new purchases
        # must also pass a current-time check, including after a worker restart.
        if not self.schedule.valid_from <= created < self.schedule.valid_until:
            raise Conflict("The offline tariff is not valid at the quote creation time.")
        expires = min(created + 600, self.schedule.valid_until)
        # Checking the digest alone would accept a consistent but incomplete graph.
        compiled = compile_ordinary_execution(revision.manifest_json, scope=self.graph.scope,
                                     capabilities=offline_profiles(), quiet_joins=quiet_join_mix_enabled(revision))
        if not compiled.valid or compiled.revision != revision:
            raise Conflict("The execution cannot be reproduced by the active compiler without bindings.")
        result = []
        windows = {p["audio_id"]: p["duration_frames"] for p in revision.manifest["timeline"]["audio"]}
        voices = {n.node_id for n in revision.nodes if n.kind == "audio"}
        for node in revision.nodes:
            if node.kind == "audio" and windows[node.asset_id] != node.request["audio"]["planned_duration_frames"]:
                raise Conflict("An executable narration requires a complete, untrimmed speech window.")
            if node.kind == "video" and not voices.issubset(node.dependencies):
                raise Conflict("Purchase planning requires narration measurements before motion.")
            if node.kind in ("silence", "timeline", "render", "captions", "verify"):
                continue
            model, charges = self.schedule.price(node)
            missing = CATEGORIES - {c.category for c in charges}
            request = digest((revision.digest, node.to_dict(), model, self.schedule.provider_account,
                              self.schedule.credential_version))
            quote = Quote(self.ledger.scope, run_id, revision.revision_id, request,
                          self.schedule.revision, charges,
                          tuple((key, "Not purchased by this synthetic request.") for key in sorted(missing)),
                          created, expires)
            if not quote.complete or not quote.ceiling_cents:
                raise Conflict("Unknown or unbounded request price; no reservation can be made.")
            result.append(Purchase(node.node_id, model, quote))
        if not result:
            raise Conflict("The run has no supported purchases.")
        return Offer(run_id, created, cap, tuple(result))

    def preview(self, run_id, *, run_cap_cents):
        with self.graph.tx(False) as cx:
            self.graph._verified_graph_rows(cx, run_id)
            revision = self.graph._read_revision(cx, run_id)
            offer = self._build(revision, run_id, run_cap_cents, int(time.time()))
            self._require_current(offer)
            return offer

    def saved_offer(self, run_id):
        """Rebuild the original plan from its scoped reservation, not today's clock.

        The single row supplies only reconstruction inputs. Verify the entire
        cohort, immutable approval and all pinned prices before returning it.
        Expired offers can recover original receipts, not extend spending.
        """
        with self.graph.tx(False) as cx:
            offer, _, _ = self._saved_cohort(cx, run_id)
            return offer

    def _saved_cohort(self, cx, run_id):
        """Share a single read snapshot with the caller inspecting these holds."""
        saved = cx.execute("SELECT quote_json,run_cap_cents FROM v3_spend_reservations "
                           "WHERE scope=? AND run_id=? LIMIT 1", (self.ledger.scope, run_id)).fetchone()
        if not saved:
            raise Conflict("There is no saved plan in this workspace.")
        nodes = self.graph._verified_graph_rows(cx, run_id)
        revision = self.graph._read_revision(cx, run_id)
        try:
            created = json.loads(saved["quote_json"])["created_at"]
            offer = self._build(revision, run_id, saved["run_cap_cents"], created)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise Conflict("The saved quote cannot be verified.") from None
        return offer, self._existing(cx, offer), nodes

    def _verify(self, cx, offer):
        self.graph._verified_graph_rows(cx, offer.run_id)
        revision = self.graph._read_revision(cx, offer.run_id)
        original = self._build(revision, offer.run_id, offer.run_cap_cents, offer.created_at)
        if original.fingerprint != offer.fingerprint:
            raise Conflict("Scope, request, provider identity or prices changed; obtain a new quote.")
        return original

    def _existing(self, cx, offer):
        rows = {r["attempt_id"]: r for r in cx.execute(
            "SELECT * FROM v3_spend_reservations WHERE run_id=?", (offer.run_id,))}
        if not rows:
            if self.ledger._has_plan(cx, offer.run_id):
                raise Conflict("The original plan reservation is missing. Reconcile first.")
            return rows
        if set(rows) != {p.attempt for p in offer.purchases}:
            raise Conflict("A partial or unrelated reservation already exists. Reconcile first.")
        for purchase in offer.purchases:
            row = rows[purchase.attempt]
            quote = purchase.quote
            if ((row["scope"], row["revision_id"], row["request_digest"], row["quote_digest"],
                 row["quote_json"], row["provider_model"], row["credential_version"],
                 row["run_cap_cents"], row["authorized_cents"]) !=
                    (self.ledger.scope, quote.revision_id, quote.request_digest, quote.digest,
                     canonical(asdict(quote)), purchase.model, self.schedule.credential_version,
                     offer.run_cap_cents, quote.ceiling_cents)):
                raise Conflict("An attempt identifier is already bound to another request or authorization.")
            if row["disposition"] == "reserved" and row["ceiling"] != quote.ceiling_cents:
                raise Conflict("The unresolved amount differs from its authorization.")
        if not cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='plan_reserved' AND detail=?",
                          (offer.run_id, offer.fingerprint)).fetchone():
            raise Conflict("Whole-plan approval evidence is missing.")
        return rows

    def compare(self, candidates, cap):
        """Read-only snapshot over authenticated, editorially ranked V3 previews.

        All entries must be comparable. A missing quote is not an expensive
        option to skip. Simulated offers use preview identities, not run IDs;
        no approval token, executable offer or new plan leaves this boundary.
        """
        identity = _editorial_identity(candidates[0][1])
        floor = candidates[0][1].manifest["duration_policy"]["minimum_frames"]
        if floor is not None and len(candidates) != 1:
            raise Conflict("Compare the exact minimum-duration plan alone. Never substitute a different edit.")
        offers = []
        for plan, revision, rank in candidates:
            if revision.scope != self.graph.scope or plan["revision_digest"] != revision.digest:
                raise Conflict("Previews must match the selected workspace and exact saved execution.")
            if _editorial_identity(revision) != identity:
                raise Conflict("Compare only alternate timings of the same story, sources, quality and duration policy.")
            offer = self._build(revision, "preview:" + plan["id"], cap, int(time.time()))
            offers.append((plan, revision, rank, offer))

        comparisons = []
        # Keep parsing and compilation outside the account lock. Check the
        # exact records again in the same locked snapshot as available funds.
        with self.graph.legacy._budget_guard(), self.graph.tx(False) as cx:
            for plan, revision, rank, offer in offers:
                current = cx.execute("SELECT * FROM v3_api_plans WHERE id=? AND scope=?",
                                     (plan["id"], self.ledger.scope)).fetchone()
                if (not current or tuple(current) != tuple(plan)
                        or cx.execute("SELECT 1 FROM v3_runs WHERE revision_id=? LIMIT 1",
                                      (revision.revision_id,)).fetchone()):
                    raise Conflict("Compare fresh, unadmitted previews only. An existing run cannot be replaced.")
                gap, window = 0, None
                # Use an independent run ceiling here so the applicable
                # account window is visible separately from the scenario cap.
                try:
                    self._check_budget(cx, offer, comparison=True)
                except _AccountGap as refusal:
                    gap, window = refusal.gap, refusal.label
                comparisons.append({"plan_id": plan["id"], "revision_id": revision.revision_id, "rank": rank,
                                    "duration_frames": revision.manifest["timeline"]["duration_frames"],
                                    "fixture_maximum_cents": offer.maximum_cents,
                                    "ceiling_gap_cents": max(0, offer.maximum_cents - cap),
                                    "account_gap_cents": gap, "account_window": window})
            now = int(time.time())
            if any(not p["created"] <= now < p["expires"] for p, _, _, _ in offers):
                raise Conflict("A preview expired. Prepare fresh offline previews before comparing.")
            for _, _, _, offer in offers:
                self._require_current(offer)

        selected = min((item for item in comparisons if not item["ceiling_gap_cents"] and not item["account_gap_cents"]),
                       key=lambda item: (item["rank"], item["fixture_maximum_cents"]), default=None)
        return {"schema_version": "cutline.offline-plan-comparison.v1", "mode": "offline",
                "pricing": "synthetic_fixture_only", "tariff_revision": self.schedule.revision,
                "comparison_cents": cap, "minimum_frames": floor, "comparisons": comparisons,
                "selected_plan_id": selected["plan_id"] if selected else None,
                "choices": ["review_selected_preview"] if selected else
                           ["review_ceiling", "reconcile_account_holds", "explicitly_revise", "cancel"],
                "account_check": "snapshot_only_recheck_at_reservation",
                "is_paid_quote": False, "provider_dispatch_authorized": False}

    def _check_budget(self, cx, offer, *, comparison=False):
        store = self.graph.legacy
        try:
            # The existing account authority alone decides admission. Only
            # diagnose a refusal, in the same locked snapshot, never override it.
            if comparison:
                store.check_account_budget(cx, offer.maximum_cents)
            else:
                store.check_budget(cx, offer.run_id, offer.run_cap_cents, offer.maximum_cents)
        except Conflict as refusal:
            for label, start, limit in (("UTC day", "date('now')", DAILY_CAP),
                                        ("UTC month", "date('now','start of month')", MONTHLY_CAP)):
                if str(refusal) != f"Not authorized: this step exceeds the {label} spending limit.":
                    continue
                window = cx.execute("SELECT unixepoch(" + start + ")").fetchone()[0]
                total = cx.execute("SELECT coalesce(sum(ceiling),0) FROM all_exposure "
                                   "WHERE created>=? OR disposition='reserved'", (window,)).fetchone()[0]
                total += store.account_budget.other_exposure(store.db, cx, window)
                total += store.account_budget.suggestion_exposure(store.db, cx, window)
                gap = total + offer.maximum_cents - limit
                if gap > 0:
                    raise _AccountGap(label, gap) from None
            raise

    def reserve(self, offer, *, approved_digest, approved_cents):
        """All or none, even across sibling workspaces. Never a dispatch permit."""
        _integer(approved_cents, "approved maximum", minimum=1, maximum=1_000_000)
        with self.graph.legacy._budget_guard(), self.graph.tx() as cx:
            offer = self._verify(cx, offer)
            if approved_digest != offer.fingerprint or approved_cents != offer.maximum_cents:
                raise Conflict("Approval must identify the complete plan and its exact maximum.")
            if self._existing(cx, offer):
                return {"replayed": True, "provider_dispatch_authorized": False}
            if offer.maximum_cents > offer.run_cap_cents:
                raise Conflict(f"Plan exceeds the authorized run limit by "
                               f"{offer.maximum_cents - offer.run_cap_cents} cents. "
                               "Increase authorization, revise the plan or cancel.")
            run = cx.execute("SELECT * FROM v3_runs WHERE id=?", (offer.run_id,)).fetchone()
            if (run["state"] != "queued" or run["cancel_requested"]
                    or cx.execute("SELECT 1 FROM v3_nodes WHERE run_id=? AND state!='pending' LIMIT 1",
                                  (offer.run_id,)).fetchone()
                    or cx.execute("SELECT 1 FROM v3_attempts WHERE run_id=? LIMIT 1", (offer.run_id,)).fetchone()
                    or cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='cancel_requested' LIMIT 1",
                                  (offer.run_id,)).fetchone()):
                raise Conflict("Only a pristine queued run can receive an initial plan reservation.")
            self._check_budget(cx, offer)
            now = self._require_current(offer)
            for p in offer.purchases:
                self.ledger._insert_reservation(cx, p.quote, p.attempt, offer.run_cap_cents,
                                                self.schedule.credential_version, p.model, now)
            self.graph._event(cx, offer.run_id, "plan_reserved", offer.fingerprint)
            self._require_current(offer)
            return {"replayed": False, "provider_dispatch_authorized": False}

    def fixture_worker(self, offer, *, handlers, poll_handlers=None):
        """Use the normal durable worker, with the submit boundary owned here.

        The handler is local synthetic I/O only, not an HTTP transport. Polling
        an accepted operation reuses its receipt and cannot obtain another grant.
        """
        from .store import V3Store, _RECEIPT
        from .worker import OperationAccepted, Worker

        with self.graph.tx(False) as cx:
            offer = self._verify(cx, offer)
            if not self._existing(cx, offer):
                raise Conflict("A complete plan reservation is required before dispatch.")
        purchases = {p.node_id: p for p in offer.purchases}

        def original_receipt(cx, run_id, node_id):
            # Delivery and billing are independent. A corrected/zero invoice
            # does not change the operation or make a missing receipt appear.
            if run_id != offer.run_id or node_id not in purchases:
                raise Conflict("The saved operation has no matching reservation.")
            row = self._existing(cx, offer)[purchases[node_id].attempt]
            if row["state"] in ("accepted", "settled", "corrected", "released"):
                return row["receipt_ref"]
            return None

        claims = V3Store(self.graph.legacy, self.graph.scope, fixture_plan_digest=offer.fingerprint,
                         fixture_receipt=original_receipt)

        def submit(context, destination):
            purchase = purchases[context.node.node_id]
            callback = handlers.get(context.node.kind)
            if not callable(callback) or not self.begin_fixture(offer, context.claim):
                raise Conflict("This request cannot be dispatched again.")
            try:
                # Account checks and COMMIT can outlast the authorization.
                # Never replay or release a committed intent on this path.
                self._require_current(offer)
                result = callback(context, destination)
            except OperationAccepted as accepted:
                # Ledger bookkeeping permits wider redacted references than
                # polling does. Never book an unpollable ID as an operation.
                if (not isinstance(accepted.receipt, str) or not _RECEIPT.fullmatch(accepted.receipt)
                        or not accepted.receipt[0].isalnum()):
                    self.ledger.record_outcome(purchase.attempt, state="uncertain")
                    raise Conflict("The submitted operation needs receipt reconciliation.") from None
                self.ledger.record_outcome(purchase.attempt, state="accepted", receipt_ref=accepted.receipt)
                raise
            except Exception:
                self.ledger.record_outcome(purchase.attempt, state="uncertain")
                raise
            self.ledger.record_outcome(purchase.attempt, state="accepted",
                                       receipt_ref="fixture:" + context.claim.attempt_id)
            return result

        return Worker(claims, handlers={**handlers, "audio": submit, "video": submit},
                      poll_handlers=poll_handlers)

    def begin_fixture(self, offer, claim):
        """One execution claim, one financial intent and one synthetic transport marker."""
        return self._begin_fixture(offer, claim)

    def _begin_fixture(self, offer, claim, *, record_opening=None):
        with self.graph.legacy._budget_guard(), self.graph.tx() as cx:
            offer = self._verify(cx, offer)
            items = {p.node_id: p for p in offer.purchases}
            if claim.run_id != offer.run_id or claim.node_id not in items:
                raise Conflict("The worker claim does not match this purchase.")
            existing = self._existing(cx, offer)
            if not existing:
                raise Conflict("A complete plan reservation is required before dispatch.")
            attempt = items[claim.node_id].attempt
            row = existing[attempt]
            if row["state"] != "prepared":
                return False
            if (any(other["state"] in ("uncertain", "dispatching")
                    or (other["state"] != "prepared" and not other["receipt_ref"])
                    for other in existing.values())
                    or self.graph._requires_requote(cx, offer.run_id)):
                raise Conflict("A plan prerequisite changed or is unresolved; reconcile before continuing.")
            self.graph._current(cx, claim, ("running",))
            run = self.ledger._graph_run(cx, row)
            self.ledger._check_graph_dispatch(cx, row, run)
            rows = self.graph._verified_graph_rows(cx, offer.run_id)
            node = next(n for n in rows if n["node_id"] == claim.node_id)
            if digest_json(self.graph._materialize(cx, run, node, rows)) != claim.request_digest:
                raise Conflict("The materialized request changed.")
            if node["kind"] == "video":
                self._require_measured_speech(cx, offer, existing)
            # Only a proven invalidation consumes the approval. Roll back its
            # tentative intent but latch a re-quote under the same account lock
            # across restart/clock rollback. Other failures abort the entire
            # transaction without consuming the original prepared reservation.
            cx.execute("SAVEPOINT plan_intent")
            try:
                self._require_current(offer)
                self.ledger._commit_intent(cx, row)
                self.graph._record_fixture_dispatch(cx, claim)
                if record_opening is not None:
                    record_opening(cx)
                self._require_current(offer)
            except QuoteInvalidated as error:
                cx.execute("ROLLBACK TO plan_intent")
                cx.execute("RELEASE plan_intent")
                self.graph._hold_plan(cx, offer.run_id)
                refusal = error
            else:
                cx.execute("RELEASE plan_intent")
                return True
        raise refusal

    def _require_measured_speech(self, cx, offer, existing):
        # Do not let a missing explicit re-quote call buy motion against a stale
        # duration. The worker hash-checks these saved inputs before the handler.
        revision = self.graph._read_revision(cx, offer.run_id)
        audio = {n.node_id: n.request["audio"] for n in revision.nodes if n.kind == "audio"}
        for purchase in offer.purchases:
            if purchase.node_id not in audio:
                continue
            saved = cx.execute("SELECT a.metadata_json FROM v3_nodes n JOIN v3_assets a "
                               "ON a.revision_id=n.asset_revision_id AND a.kind='audio' "
                               "WHERE n.run_id=? AND n.node_id=? AND n.state='done'",
                               (offer.run_id, purchase.node_id)).fetchone()
            if not saved or not existing[purchase.attempt]["receipt_ref"]:
                raise Conflict("A narration prerequisite is missing.")
            meta = json.loads(saved["metadata_json"])
            measured = (meta["sample_count"] * 30 + meta["sample_rate"] - 1) // meta["sample_rate"]
            if measured != audio[purchase.node_id]["planned_duration_frames"]:
                raise Conflict("Measured speech changed. Re-quote remaining requests before buying motion.")

    @staticmethod
    def _source_spec(node):
        # Requested speech is the same recording when only its edit window
        # changes. No other prompt/voice/dependency change is ignored.
        spec = node.to_dict()
        if node.kind == "audio":
            audio = spec["request"]["audio"]
            audio.pop("planned_duration_frames")
            audio.pop("measured_duration_frames")
        return spec

    def _custody(self, cx, offer, rows, current, proposed):
        """Resolve asset/transport ownership separately from invoice settlement.

        A charge, no-charge or correction is not a transport outcome. A saved
        receipt without a delivered artifact stays pending. A completed,
        verified artifact with a receipt is still reusable if billing is zero.
        """
        from .assets import AssetStore

        assets = AssetStore(self.graph)
        old = {n.node_id: n for n in current.nodes}
        new = {n.node_id: n for n in proposed.nodes}
        inputs = {p.node_id: rows[p.attempt] for p in offer.purchases}
        materialized = self.graph._verified_graph_rows(cx, offer.run_id)
        saved = {r["node_id"]: r for r in materialized}
        timeline = proposed.manifest["timeline"]
        audio = {p["audio_id"]: p for p in timeline["audio"]}
        video = {p["shot_id"]: p for p in timeline["video"]}

        pending = []
        for node_id, bill in inputs.items():
            state = saved[node_id]["state"]
            if (state in ("dispatching", "accepted", "uncertain")
                    or bill["state"] in ("dispatching", "uncertain")
                    or (bill["receipt_ref"] and state != "done")
                    or (bill["state"] in ("accepted", "settled", "corrected") and not bill["receipt_ref"])):
                pending.append(node_id)

        @lru_cache(maxsize=None)
        def reusable(node_id):
            node = old.get(node_id)
            if (node is None or node_id not in new
                    or self._source_spec(node) != self._source_spec(new[node_id])
                    or saved[node_id]["state"] != "done"
                    or not all(reusable(dep) for dep in node.dependencies)):
                return False
            if node_id in inputs:
                bill = inputs[node_id]
                if node_id in pending or not bill["receipt_ref"]:
                    return False
            asset = assets.get(saved[node_id]["asset_revision_id"])
            producer = cx.execute(
                "SELECT t.run_id,t.node_id,t.revision_id,t.request_digest FROM v3_assets a "
                "JOIN v3_attempts t ON t.id=a.producer_attempt_id WHERE a.revision_id=?",
                (asset.revision_id,)).fetchone()
            concrete = self.graph._materialize(cx, {"revision_id": current.revision_id},
                                               saved[node_id], materialized)
            if (asset.asset_id != node.asset_id or asset.producer_node_id != node_id
                    or asset.kind != node.artifact_kind or producer is None
                    or tuple(producer) != (offer.run_id, node_id, current.revision_id, digest_json(concrete))):
                raise Conflict("Saved evidence does not match this purchase and its inputs.")
            assets.path(asset, verify=True)
            meta = asset.metadata
            if node.kind == "audio":
                window = audio[node.asset_id]["duration_frames"]
                remainder = window * meta["sample_rate"] - 30 * meta["sample_count"]
                if not 0 <= remainder <= meta["sample_rate"]:
                    raise Conflict("The proposed timeline does not fit the measured narration. "
                                   "Place the whole recording and account for intentional silence.")
            elif node.kind == "video":
                placement = video[node.asset_id]
                end = placement["source_in_frame"] + placement["duration_frames"]
                if end * meta["duration_den"] > 30 * meta["duration_num"]:
                    raise Conflict("The new placement exceeds the saved motion. Revise the shot request.")
            return True

        return {p.node_id for p in offer.purchases if reusable(p.node_id)}, pending

    def replacement_impact(self, offer, *, node_id, asset_revision_id):
        """Inspect a specific saved purchase; neither freeze nor authorize an edit.

        A replacement of the same request still invalidates every transitive
        consumer. Only independently verified, unaffected purchased media is
        listed for reuse. No replacement execution or fresh spend is admitted.
        """
        with self.graph.tx(False) as cx:
            offer = self._verify(cx, offer)
            rows = self._existing(cx, offer)
            if not rows or not any(p.node_id == node_id for p in offer.purchases):
                raise Conflict("Choose a purchase from the original reserved plan.")
            current = self.graph._read_revision(cx, offer.run_id)
            saved = {row["node_id"]: row for row in self.graph._verified_graph_rows(cx, offer.run_id)}
            if (saved[node_id]["state"] != "done" or not asset_revision_id
                    or saved[node_id]["asset_revision_id"] != asset_revision_id):
                raise Conflict("Select the original completed asset revision before replacing it.")
            reusable, pending = self._custody(cx, offer, rows, current, current)
            if node_id not in reusable:
                raise Conflict("Restore or reconcile this purchase before replacing it.")
            affected = {node_id}
            # A consumer may precede its dependency in the manifest.
            while dependents := {node.node_id for node in current.nodes if node.node_id not in affected
                                 and affected.intersection(node.dependencies)}:
                affected.update(dependents)
            return {"run_id": offer.run_id, "revision_id": current.revision_id,
                    "node_id": node_id, "asset_revision_id": asset_revision_id,
                    "invalidated": [node.node_id for node in current.nodes if node.node_id in affected],
                    "unaffected_purchases": sorted(reusable - affected), "awaiting_evidence": pending,
                    "retained_cents": sum(row["ceiling"] for row in rows.values()),
                    "requires_new_approval": True, "provider_dispatch_authorized": False}

    def requote(self, offer, proposed_revision):
        """Freeze first, then project a changed remaining plan. Never release money.

        This internal fixture accepts an unbound revision, not a request body or
        an already bound TimingService document. A rejected edit
        must still leave the previous purchases frozen. Historical amounts remain
        visible until an operator verifies non-dispatch / final billing.
        """
        with self.graph.legacy._budget_guard(), self.graph.tx() as cx:
            offer = self._verify(cx, offer)
            if not self._existing(cx, offer):
                raise Conflict("There is no initial plan reservation.")
            self.graph._hold_plan(cx, offer.run_id)
        with self.graph.tx(False) as cx:
            current = self.graph._read_revision(cx, offer.run_id)
            cap = offer.run_cap_cents
            proposed = self._build(proposed_revision, offer.run_id, cap, int(time.time()))
            floor = current.manifest["duration_policy"]["minimum_frames"]
            if proposed_revision.manifest["duration_policy"]["minimum_frames"] != floor:
                raise Conflict("A timing adjustment may not change the optional minimum.")
            rows = self._existing(cx, offer)
            reusable, pending = self._custody(cx, offer, rows, current, proposed_revision)
            retained = sum(row["ceiling"] for row in rows.values())
            # This is a what-if, NOT permission to release or reuse funds.
            conditional_credit = sum(r["ceiling"] for r in rows.values() if r["state"] == "prepared")
            # Never propose repurchasing an in-flight request. No executable
            # total exists until the result and its measured inputs are known.
            remaining = [p for p in proposed.purchases if p.node_id not in reusable and p.node_id not in pending]
            new_cost = None if pending else sum(p.quote.ceiling_cents for p in remaining)
            projected = None if pending else retained - conditional_credit + new_cost
            self._require_current(proposed)
            return {"plan_digest": proposed.fingerprint, "retained_cents": retained,
                    "awaiting_evidence": pending, "remaining_cents": new_cost,
                    "pending_unsent_review_cents": conditional_credit,
                    "projected_after_review_cents": projected,
                    "shortfall_after_review_cents": None if pending else max(0, projected - cap),
                    "shortfall_without_release_cents": None if pending else max(0, retained + new_cost - cap),
                    "remaining": [{"node_id": p.node_id, **p.quote.public()} for p in remaining],
                    "requires_reconciliation_and_new_approval": True, "provider_dispatch_authorized": False}

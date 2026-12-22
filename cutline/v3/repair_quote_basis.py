"""Read-only #90 → #93 binding; not a quote, consent or spending authority."""
from dataclasses import asdict, dataclass
import hashlib
import json
import re

from .continuity import _profile, _require
from .continuity_repair import _pin
from .execution import canonical, digest_json
from .repair_selection_journal import RepairSelectionVersion, _verify_version
from .repair_selection_service import RepairSelectionService
from .repair_selection_store import load_head

SCHEMA = "cutline.repair-quote-basis.v1"
_MAX_SOURCE_BYTES = 256 * 1024 * 1024
_SHA = re.compile(r"[a-f0-9]{64}")


@dataclass(frozen=True)
class RepairQuoteBasis:
    """Canonical server-derived identity; only a separate #93 authority can quote."""
    _document_json: str

    @property
    def document(self):
        return json.loads(self._document_json)

    @property
    def digest(self):
        return digest_json(self.document)

    def public(self):
        return {**self.document, "basis_sha256": self.digest, "quote_status": "held",
                "maximum_provider_cost_cents": None,
                "unverified": ["replacement adapter qualification", "account-specific billing terms",
                               "complete request and output price bounds"],
                "is_paid_quote": False, "consent_available": False,
                "provider_dispatch_authorized": False}


class RepairQuoteReader:
    def __init__(self, store):
        self.selection = RepairSelectionService(store)
        self.store, self.repair = store, self.selection.repair

    def read(self, run_id):
        with self.repair.continuity._review_lock(), self.store.tx(False, share_reads=True, timeout=.25) as cx:
            return self._current_locked(cx, run_id)

    def recheck(self, run_id, *, expected_selection, expected_basis_sha256):
        """Compare exact current read evidence; never use as a future write guard itself."""
        _require(expected_selection is not None and expected_basis_sha256 is not None, "REPAIR_QUOTE_BASIS_STALE")
        with self.repair.continuity._review_lock(), self.store.tx(False, share_reads=True, timeout=.25) as cx:
            return self._current_locked(cx, run_id, expected_selection=expected_selection,
                                        expected_basis_sha256=expected_basis_sha256)

    def _current_locked(self, cx, run_id, *, expected_selection=None, expected_basis_sha256=None):
        # #93 may use this internal boundary only while already holding the
        # same continuity lock and its own controlling transaction. A caller
        # must not release either before any eventual consent/reservation CAS.
        if expected_selection is not None or expected_basis_sha256 is not None:
            _require(type(expected_selection) is RepairSelectionVersion
                and type(expected_basis_sha256) is str and bool(_SHA.fullmatch(expected_basis_sha256)),
                "REPAIR_QUOTE_BASIS_STALE")
            _verify_version(expected_selection)
        key = self.selection._key(cx, run_id)
        head = load_head(cx, key, run_id)
        if expected_selection is not None:
            _require(head is not None and head.version == expected_selection, "REPAIR_QUOTE_BASIS_STALE")
        _require(head is not None and head.selected is not None, "REPAIR_SELECTION_REQUIRED")
        chosen = head.selected
        observed, report = self.selection._resolve(cx, key, run_id, chosen.repair_revision,
                                                  chosen.previous.session_id)
        _require(observed == chosen, "REPAIR_QUOTE_BASIS_STALE")
        source_rows = self._source_pins(cx, run_id, report)
        candidate_rows = self._replacement_pins(report)
        old, new = report["before"], report["after"]
        body = {"schema_version": SCHEMA, "scope": key.scope.to_dict(), "edit_id": key.edit_id,
                "principal_id": key.principal_id, "run_id": run_id,
                "selection_version": asdict(head.version), "selection": asdict(chosen),
                "repair_policy": report["policy"], "graph_digest": digest_json({"before": old, "after": new}),
                "previous_binding": report["previous_binding"], "proposed_binding": report["proposed_binding"],
                "historical_sources": source_rows, "replacement_candidates": candidate_rows,
                "affected_shots": report["affected_shots"], "unchanged_shots": report["unchanged_shots"],
                "removed_shots": sorted(set(old) - set(new)),
                "export_reassessment_required": report["export_reassessment_required"]}
        result = RepairQuoteBasis(canonical(body))
        if expected_basis_sha256 is not None:
            _require(result.digest == expected_basis_sha256, "REPAIR_QUOTE_BASIS_STALE")
        return result

    def _source_pins(self, cx, run_id, report):
        result, assets_by_revision = [], {}
        for shot_id in sorted(report["before"]):
            asset, producer = self.repair._completed_shot(run_id, shot_id)
            assets_by_revision[asset.revision_id] = asset
            # Keep the original completed attempt identity *and* its current
            # custody in the same scoped snapshot as the selection and graph.
            # Receipt hashes and offline fixture state are never spend authority.
            node_id = "video:" + shot_id
            attempt = cx.execute(
                "SELECT t.transport,t.state AS attempt_state,n.generation,r.state AS run_state,r.cancel_requested, "
                "CASE WHEN typeof(t.receipt)='text' AND length(CAST(t.receipt AS BLOB)) BETWEEN 1 AND 4096 "
                "THEN t.receipt END AS bounded_receipt, t.receipt IS NOT NULL AS has_receipt "
                "FROM v3_attempts t JOIN v3_nodes n ON n.run_id=t.run_id AND n.node_id=t.node_id "
                "JOIN v3_runs r ON r.id=t.run_id AND r.revision_id=t.revision_id "
                "JOIN v3_assets a ON a.revision_id=t.asset_revision_id AND a.producer_attempt_id=t.id "
                "WHERE t.id=? AND t.run_id=? AND t.node_id=? AND t.revision_id=? "
                "AND t.request_digest=? AND a.revision_id=? AND n.asset_revision_id=a.revision_id "
                "AND a.producer_node_id=n.node_id AND n.state='done' AND t.state='completed'",
                (producer["attempt_id"], run_id, node_id, producer["execution_revision_id"],
                 producer["request_digest"], asset.revision_id)).fetchone()
            _require(attempt is not None and attempt["transport"] in ("local", "synthetic_offline")
                     and type(attempt["generation"]) is int and attempt["generation"] >= 0
                     and attempt["cancel_requested"] in (0, 1), "REPAIR_QUOTE_CUSTODY_HOLD")
            receipt = attempt["bounded_receipt"]
            _require(not attempt["has_receipt"] or receipt is not None, "REPAIR_QUOTE_RECEIPT_HOLD")
            receipt_hash = None if receipt is None else hashlib.sha256(receipt.encode("utf-8")).hexdigest()
            asset_pin = _pin(asset)
            custody = digest_json({"schema_version": "cutline.repair-source-custody.v1",
                "scope": self.store.scope.to_dict(), "run_id": run_id, "node_id": node_id,
                "execution_revision_id": producer["execution_revision_id"], "asset": asset_pin,
                "producer_attempt_id": producer["attempt_id"], "original_request_sha256": producer["request_digest"],
                "receipt_sha256": receipt_hash, "transport": attempt["transport"],
                "attempt_state": attempt["attempt_state"], "node_generation": attempt["generation"],
                "run_state": attempt["run_state"], "cancel_requested": bool(attempt["cancel_requested"])})
            result.append({"shot_id": shot_id, "asset": asset_pin, "provenance": asset.provenance,
                           "producer_attempt_id": producer["attempt_id"], "receipt_sha256": receipt_hash,
                           "original_request_sha256": producer["request_digest"], "producer_custody_sha256": custody,
                           "status": ("preserve" if shot_id in report["unchanged_shots"] else "reassess")})
        _require(sum(a.size_bytes for a in assets_by_revision.values()) <= _MAX_SOURCE_BYTES,
                 "REPAIR_QUOTE_SOURCE_LIMIT")
        for asset in assets_by_revision.values():
            self.repair.assets.path(asset, verify=True)
        return result

    def _replacement_pins(self, report):
        asset, document = self.repair.continuity._load(report["proposed_binding"]["revision_id"], "binding")
        _require(_pin(asset) == report["proposed_binding"], "REPAIR_QUOTE_BASIS_STALE")
        shots = {shot["id"]: shot for shot in document["manifest"]["shots"]}
        result = []
        for shot_id in report["rebuild_candidates"]:
            graph_node = report["after"][shot_id]
            generation = shots[shot_id]["generation"]
            capability_id = generation["capability_id"]
            pin = document["capabilities"][capability_id]
            profile = self.repair.continuity.capabilities.get(capability_id)
            # The candidate binding stores only revision and digest under its
            # capability ID. Resolve names from the same runtime registry used
            # by the binder, but only when the complete profile still hashes
            # to the immutable pin. Never infer names from a revision string.
            _require(profile is not None and pin == {"revision": profile.revision,
                "sha256": digest_json(_profile(profile))}, "REPAIR_QUOTE_CAPABILITY_HOLD")
            capability = {"id": capability_id, "revision": profile.revision, "sha256": pin["sha256"],
                          "provider": profile.provider, "model": profile.model}
            result.append({"shot_id": shot_id, "effective_request_sha256": graph_node["request_digest"],
                           "conditioning_parents": graph_node["conditioning_parents"],
                           "references": graph_node["references"],
                           "capability": capability,
                           "generation": {name: generation[name] for name in ("mode", "duration_frames", "width", "height")}})
        return result

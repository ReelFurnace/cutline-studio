"""Scoped, read-only repair advice for the private #91 fixture review.

The active selection belongs to this offline review instance. A selection or
reselection expires earlier advice even if all selected bytes are identical.
Nothing here can create an owner repair selection, change media, or dispatch.
"""
from copy import deepcopy
from dataclasses import dataclass
from secrets import token_hex
from threading import RLock

from ..db import Conflict
from . import continuity_character_calibration as character
from . import continuity_geography_calibration as geography
from . import continuity_prop_calibration as prop
from .assets import AssetStore
from .continuity import ContinuityService, _require
from .continuity_repair import ContinuityRepairService
from .execution import digest_json


@dataclass(frozen=True)
class FixtureReviewPin:
    selection_id: str
    binding_sha256: str
    report_sha256: str


def _empty(status, reason):
    return {"status": status, "reason": reason, "affected_shots": [], "review_shots": [],
            "unaffected_shots": [], "reasons": [], "manual_review": [], "creative_status": "not_assessed",
            "production_qualified": False, "repair_authorized": False,
            "provider_dispatch_authorized": False}


def _intervals(item, key, conflicts):
    return [tuple(row["frames"]) for row in item[key] if conflicts(row)]


def _dimensions(item, profile):
    if profile == character.PROFILE:
        for name, dim in item["dimensions"].items():
            spans = _intervals(dim, "evidence",
                lambda row: row["observed"] not in (None, dim["expected"]))
            yield name, dim["status"], dim["reason"], spans
    elif profile == prop.PROFILE:
        spans = _intervals(item, "conflicting_intervals", lambda _: True)
        if item["status"] == "fail" and not spans and item["cut"] is not None:
            start = item["requested_interval"][0]
            spans = [(start, start + 1)]
        yield "prop_custody", item["status"], item["reason"], spans
    elif profile == geography.PROFILE:
        spans = _intervals(item, "evidence",
            lambda row: row["location"] not in (None, item["location"]))
        yield "location", item["status"], item["reason"], spans


class SyntheticContinuityRepairReview:
    """One private reviewer selection on the existing sealed fixture assets.

    Authored bindings come from a trusted offline caller, never from a
    caller-supplied assessor report. Only positive evidence of contradiction
    nominates a shot, while unresolved observations ask for review instead.
    """

    def __init__(self, assets):
        if type(assets) is not AssetStore:
            raise TypeError("Expected one fixture asset store.")
        self._assets = assets
        self._lock = RLock()
        self._active = None

    def clear(self):
        with self._lock:
            self._active = None

    def select_character(self, entity_id, face, shots, *, expected_binding_sha256):
        return self._select(character, (entity_id, face), shots, expected_binding_sha256)

    def select_prop(self, prop_id, shots, *, expected_binding_sha256):
        return self._select(prop, (prop_id,), shots, expected_binding_sha256)

    def select_geography(self, shots, *, expected_binding_sha256):
        return self._select(geography, (), shots, expected_binding_sha256)

    def _select(self, module, args, shots, expected):
        with self._lock:
            return self._replace_selection(module, args, shots, expected)

    def _replace_selection(self, module, args, shots, expected):
        self._active = None
        assessor = {character: character.assess_synthetic_character, prop: prop.assess_synthetic_prop,
                    geography: geography.assess_synthetic_geography}[module]
        if self._assets.store.scope != module.FIXTURE_SCOPE or type(shots) is not tuple:
            return None
        # The fixture binders require tuples of frozen requirements.
        # Ensure the assessed rows also match every exact source pin.
        report = assessor(*args, shots, assets=self._assets, expected_binding_sha256=expected)
        fields = ("shot_id", "requirement_id", "footage_revision_id", "footage_sha256")
        if (report["binding_sha256"] is None or len(report["findings"]) != len(shots)
                or any(any(item[key] != getattr(shot, key) for key in fields)
                       for shot, item in zip(shots, report["findings"], strict=True))):
            return None

        # Unreadable but selected footage is still part of the advice binding.
        # A legitimate no-footage requirement has no revision to pin; a claimed
        # revision that cannot prove its current sealed bytes blocks the handoff.
        pins = []
        try:
            for shot in shots:
                if shot.footage_revision_id is None:
                    continue
                asset = self._assets.get(shot.footage_revision_id)
                if (asset.sha256 != shot.footage_sha256 or asset.provenance != "synthetic_offline"
                        or asset.kind != "video" or asset.asset_id != shot.shot_id):
                    return None
                self._assets.path(asset, verify=True)
                pins.append(asset)
        except (Conflict, OSError):
            return None
        advice = _empty(report["status"], report["reason"])
        advice["fps"] = report["fps"]
        for shot, item in zip(shots, report["findings"], strict=True):
            states = set()
            for dimension, state, reason, spans in _dimensions(item, module.PROFILE):
                states.add(state)
                if state == "fail" and spans and item["decoded_rgb_sha256"] is not None:
                    advice["reasons"].append({
                        "dimension": dimension, "reason": reason, "shot_id": shot.shot_id,
                        "requirement_id": shot.requirement_id, "frames": [list(span) for span in spans],
                        "footage_revision_id": shot.footage_revision_id, "footage_sha256": shot.footage_sha256,
                        "decoded_rgb_sha256": item["decoded_rgb_sha256"],
                    })
                elif state != "pass":
                    states.add("inconclusive")  # never nominate an unsupported failure
                    advice["manual_review"].append({
                        "dimension": dimension, "reason": reason if state == "inconclusive" else "evidence_unavailable",
                        "shot_id": shot.shot_id, "requirement_id": shot.requirement_id,
                        "requested_interval": item["requested_interval"],
                    })
            if any(row["shot_id"] == shot.shot_id for row in advice["reasons"]):
                advice["affected_shots"].append(shot.shot_id)
            if "inconclusive" in states:
                advice["review_shots"].append(shot.shot_id)
            if states == {"pass"}:
                advice["unaffected_shots"].append(shot.shot_id)
        pin = FixtureReviewPin(token_hex(16), report["binding_sha256"], digest_json(report))
        self._active = (pin, tuple(pins), advice, (module, args, shots))
        return pin

    def read(self, expected):
        """Project current advice or a hold; never replay a detached verdict."""
        with self._lock:
            return self._read_current(expected)

    def _read_current(self, expected):
        current = self._active
        if current is None or type(expected) is not FixtureReviewPin or expected != current[0]:
            return _empty("stale", "selection_changed")
        try:
            for asset in current[1]:
                self._assets.path(asset, verify=True)
        except (Conflict, OSError):
            self._active = None  # observed broken custody cannot revive a historical selection
            return _empty("stale", "fixture_custody_changed")
        return deepcopy(current[2])

    def verify_bounded_repair(self, expected, *, origin_run_id, origin_binding,
                              repair_revision, expected_repair_sha256, proposed_binding):
        """Validate a real fixture-only #90 repair record against current #91 advice.

        This compares the same saved origin, assessment and current proposal
        under the review locks. It is a dry run; no selection or quote authority
        is created. Only text corrections to exactly nominated shots qualify.
        """
        with self._lock:
            advice = self._read_current(expected)
            _require(advice["status"] == "fail" and advice["affected_shots"],
                     "FIXTURE_REPAIR_ADVICE_NOT_CURRENT")
            module, authored, assessed_shots = self._active[3]
            _require(module is character, "FIXTURE_REPAIR_INTENT_UNSUPPORTED")
            lead_id, face = authored
            nominated = set(advice["affected_shots"])
            footage = {asset.asset_id: asset.revision_id for asset in self._active[1]}
            service = ContinuityRepairService(ContinuityService(self._assets.store))
            with service.continuity._review_lock():
                predecessor = service._predecessor(origin_binding, origin_run_id)
                revision = service.store.load_revision(origin_run_id)
                parked = service.store.get_run(origin_run_id)
                original_sources = {node.asset_id: node.request.get("source_revision_id")
                                    for node in revision.nodes if node.kind == "video"}
                _require(revision.mode == "offline" and footage == original_sources
                         and revision.digest == predecessor["execution_digest"]
                         and parked is not None and parked["state"] == "cancelled"
                         and parked["attempt_count"] == 0,
                         "FIXTURE_REPAIR_ORIGIN_CHANGED")

                _, before_binding = service.continuity._load(origin_binding, "binding")
                placements = before_binding["manifest"]["timeline"]["video"]
                cut_order = [entry["shot_id"] for entry in sorted(placements, key=lambda entry: entry["start_frame"])]
                _require(cut_order == [item.shot_id for item in assessed_shots]
                         and len(before_binding["shots"]) == len(assessed_shots),
                         "FIXTURE_REPAIR_INTENT_CHANGED")
                for bound, assessed in zip(before_binding["shots"], assessed_shots, strict=True):
                    entities = bound["entities"]
                    _require(bound["shot_id"] == assessed.shot_id and len(entities) == 1,
                             "FIXTURE_REPAIR_INTENT_CHANGED")
                    lead = entities[0]
                    declared_change = assessed.entry == "declared_wardrobe_change"
                    _require(lead["entity_id"] == lead_id and lead["kind"] == "character"
                             and lead["identity"] == {"code": face}
                             and lead["start_state"] == lead["end_state"] == {"coat": assessed.coat}
                             and lead["permitted_change_keys"] == []
                             and lead["between_appearances_change_keys"] == (["coat"] if declared_change else [])
                             and ((type(lead["change_reason"]) is str and bool(lead["change_reason"].strip()))
                                  if declared_change else lead["change_reason"] is None),
                             "FIXTURE_REPAIR_INTENT_CHANGED")

                report = service._verify_impact_locked(repair_revision, expected_digest=expected_repair_sha256,
                    proposed_binding=proposed_binding, proposed_lineage=None)
                _require(report["previous_binding"] == predecessor["binding"]
                         and report["previous_lineage"] is None
                         and report["provider_dispatch_authorized"] is False
                         and report["quote"]["status"] == "unavailable", "FIXTURE_REPAIR_ORIGIN_CHANGED")
                _require(set(report["directly_changed_shots"]) == set(report["affected_shots"])
                         == set(report["rebuild_candidates"]) == nominated
                         and set(report["unchanged_shots"]) == set(footage) - nominated,
                         "FIXTURE_REPAIR_OUTSIDE_ADVICE")

                _, after = service.continuity._load(proposed_binding, "binding")
                before = revision.manifest
                observed = after["manifest"]
                old_rows, new_rows = before["shots"], observed["shots"]
                mutable_fields = {"draft", "draft_digest", "manifest", "manifest_digest"}
                _require({k: v for k, v in before_binding.items() if k not in mutable_fields}
                         == {k: v for k, v in after.items() if k not in mutable_fields}
                         and {k: v for k, v in before.items() if k != "shots"}
                         == {k: v for k, v in observed.items() if k != "shots"}
                         and [{k: v for k, v in row.items() if k != "prompt"} for row in old_rows]
                         == [{k: v for k, v in row.items() if k != "prompt"} for row in new_rows]
                         and {a["id"] for a, b in zip(old_rows, new_rows, strict=True)
                              if a["prompt"] != b["prompt"]} == nominated,
                         "FIXTURE_REPAIR_OUTSIDE_ADVICE")
                _require(service.store.get_run(origin_run_id) == parked, "FIXTURE_REPAIR_ORIGIN_CHANGED")
                _require(self._read_current(expected) == advice, "FIXTURE_REPAIR_ADVICE_NOT_CURRENT")
                return {
                    "status": "verified_offline_repair_impact",
                    "selection": expected,
                    "origin_run_id": origin_run_id, "repair_revision": repair_revision,
                    "repair_set_sha256": report["repair_set_digest"],
                    "affected_shots": report["affected_shots"], "unchanged_shots": report["unchanged_shots"],
                    "retained_footage": {k: footage[k] for k in report["unchanged_shots"]},
                    "current_creative_status": "not_assessed", "selection_authorized": False,
                    "repair_authorized": False, "provider_dispatch_authorized": False,
                    "production_qualified": False,
                }


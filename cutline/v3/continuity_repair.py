"""Offline reference lineage and an exact, non-executable repair handoff.

A chronological cut or a bare manifest ordering dependency is not proof that a
shot's pixels conditioned another shot. Only a selected, reviewed frame with an
exact authorized predecessor run and an explicit dependency adds a media edge.
This service never mutates a past run, releases funds or generates footage.
"""
from fractions import Fraction
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from ..db import Conflict
from .api import APIError, read_json
from .continuity import (ContinuityError, ContinuityService, MAX_IMAGE_PIXELS, MAX_RECORD,
                         MAX_REFERENCE_BYTES, POLICY, ReferenceBinding, SCHEMAS, _identifier, _require)
from .execution import canonical, digest_json
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, disk_preflight, probe_video
from .measured_edit import _read_verified

FRAME_SCHEMA = "cutline.continuity.extracted-frame.v1"
FRAME_PRODUCER = "continuity:extracted-frame"
REPAIR_POLICY = "cutline.continuity-repair.1"
_RECORD_SCHEMAS = {kind: "cutline.continuity." + kind + ".v1" for kind in ("lineage", "repair")}
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_RUN = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
_MOV = ["-v", "error", "-threads", "1", "-protocol_whitelist", "file",
        "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
_VIDEO_MEASUREMENTS = ("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den")


def _pin(asset):
    return {"revision_id": asset.revision_id, "sha256": asset.sha256}


def _same_pin(asset, pin):
    return _pin(asset) == pin


class ContinuityRepairService:
    def __init__(self, continuity: ContinuityService):
        _require(type(continuity) is ContinuityService, "TRUSTED_SCOPE_REQUIRED")
        self.continuity, self.store, self.assets = continuity, continuity.store, continuity.assets

    def _save_record(self, kind, data):
        """Save only the new repair-layer evidence; do not extend the pinned binder."""
        schema = _RECORD_SCHEMAS[kind]
        document = {"schema_version": schema, "scope": self.continuity.scope.to_dict(), **data}
        raw = canonical(document).encode("utf-8")
        _require(len(raw) <= MAX_RECORD, "CONTINUITY_RESOURCE_LIMIT",
                 "Reduce the bounded repair record before saving it.")
        with TemporaryDirectory(prefix="continuity-repair-", dir=self.assets.private_directory("work")) as scratch:
            path = Path(scratch) / "record.json"
            path.write_bytes(raw)
            return self.assets.ingest(path, asset_id="_continuity_" + kind, kind="json",
                metadata={"schema_version": schema}, provenance="derived_offline",
                producer_node_id="continuity:" + kind)

    def _load_record(self, revision, kind):
        schema = _RECORD_SCHEMAS[kind]
        try:
            asset = self.assets.get(revision)
            _require(asset.kind == "json" and asset.asset_id == "_continuity_" + kind
                and asset.provenance == "derived_offline" and asset.metadata == {"schema_version": schema}
                and asset.producer_node_id == "continuity:" + kind
                and 0 < asset.size_bytes <= MAX_RECORD, "UNTRUSTED_CONTINUITY_RECORD")
            document = read_json(self.continuity._asset_bytes(asset, MAX_RECORD))
            _require(document.get("schema_version") == schema and document.get("scope") == self.continuity.scope.to_dict(),
                     "CONTINUITY_SCOPE")
            return asset, document
        except (Conflict, APIError, OSError):
            raise ContinuityError("CONTINUITY_RECORD_UNAVAILABLE") from None

    def read_impact(self, repair_revision):
        """Read historical repair evidence without claiming current rights or consent."""
        return self._load_record(repair_revision, "repair")[1]

    def _verify_current_binding_locked(self, binding_revision):
        """Use original binder computation inside the already-held review lock.

        Calling ContinuityService.revalidate() would acquire the same file
        lock again. Keep the original pinned module and bind policy unchanged.
        Only omitted-reference explanations may differ from the saved record.
        """
        asset, saved = self.continuity._load(binding_revision, "binding")
        _require(saved.get("policy") == POLICY, "CONTINUITY_POLICY_CHANGED")
        expected = self.continuity._compute(saved["draft"], saved["bible"]["revision_id"], tuple(saved["approvals"]))
        expected = {"schema_version": SCHEMAS["binding"], "scope": self.continuity.scope.to_dict(), **expected}

        def authority(document):
            return {**document, "shots": [{**shot, "references": [r for r in shot["references"] if r["included"]]}
                                           for shot in document["shots"]]}

        _require(authority(saved) == authority(expected), "BINDING_CHANGED")
        return ReferenceBinding(asset, canonical(saved))

    def _completed_shot(self, run_id, shot_id):
        _require(type(run_id) is str and bool(_RUN.fullmatch(run_id)), "FRAME_SOURCE_UNAVAILABLE")
        _identifier(shot_id)
        node_id = "video:" + shot_id
        try:
            with self.store.tx(False) as cx:
                revision = self.store._read_revision(cx, run_id)
                row = next((r for r in self.store._verified_graph_rows(cx, run_id)
                            if r["node_id"] == node_id), None)
                _require(row is not None and row["state"] == "done" and row["asset_revision_id"],
                         "FRAME_SOURCE_UNAVAILABLE")
                source_id = row["asset_revision_id"]
                attempt = cx.execute("SELECT t.id,t.request_digest,t.request_json FROM v3_assets a "
                    "JOIN v3_attempts t ON t.id=a.producer_attempt_id "
                    "WHERE a.revision_id=? AND a.asset_id=? AND a.producer_node_id=? AND a.kind='video' "
                    "AND t.run_id=? AND t.node_id=? AND t.state='completed' "
                    "AND t.revision_id=? AND t.asset_revision_id=a.revision_id",
                    (source_id, shot_id, node_id, run_id, node_id, revision.revision_id)).fetchone()
                # An explicitly bound import is not a generated shot from this
                # attempt. Do not invent generation or source receipt lineage.
                _require(attempt is not None, "FRAME_SOURCE_PRODUCER")
                request = json.loads(attempt["request_json"])
                _require(type(request) is dict and digest_json(request) == attempt["request_digest"]
                         and request.get("schema_version") == "cutline.node-request.v1"
                         and request.get("execution_revision_id") == revision.revision_id
                         and request.get("node_digest") == row["request_digest"]
                         and request.get("provider_dispatch_authorized") is False, "FRAME_SOURCE_PRODUCER")
            asset = self.assets.get(source_id)
        except (Conflict, ValueError, TypeError, KeyError, RecursionError) as error:
            if isinstance(error, ContinuityError):
                raise
            raise ContinuityError("FRAME_SOURCE_UNAVAILABLE") from None
        return asset, {"run_id": run_id, "shot_id": shot_id, "execution_revision_id": revision.revision_id,
                       "attempt_id": attempt["id"], "request_digest": attempt["request_digest"],
                       "asset": _pin(asset)}

    def extract_reference_frame(self, run_id, *, shot_id, frame_index):
        """Capture one PNG from an actual retained local shot; does not approve it."""
        asset, source = self._completed_shot(run_id, shot_id)
        runner = ToolRunner()
        parent = self.assets.private_directory("work")
        try:
            meta = asset.metadata
            _require(type(meta) is dict and type(meta.get("frame_count")) is int, "FRAME_SOURCE_MEASUREMENT")
            _require(type(frame_index) is int and 0 <= frame_index < meta["frame_count"]
                     and frame_index < DEFAULT_LIMITS.max_frames, "FRAME_INDEX")
            disk_preflight(parent, required_bytes=asset.size_bytes + MAX_REFERENCE_BYTES, limits=DEFAULT_LIMITS)
            with TemporaryDirectory(prefix="reference-frame-", dir=parent) as scratch:
                directory = Path(scratch)
                video, png = directory / "original.mp4", directory / "reference.png"
                _read_verified(self.assets, asset, limit=DEFAULT_LIMITS.max_input_bytes, destination=video)
                measured = probe_video(video, runner=runner)
                _require(all(measured[k] == meta[k] for k in _VIDEO_MEASUREMENTS)
                         and measured["width"] * measured["height"] <= MAX_IMAGE_PIXELS,
                         "FRAME_SOURCE_MEASUREMENT")
                evidence = json.loads(runner.run("ffprobe", [*_MOV, "-select_streams", "v:0", "-show_frames",
                    "-show_entries", "stream=time_base:frame=best_effort_timestamp", "-of", "json", video],
                    cwd=directory, timeout=40))
                stamps, streams = evidence["frames"], evidence["streams"]
                _require(len(stamps) == measured["frame_count"] and len(streams) == 1, "FRAME_SOURCE_MEASUREMENT")
                timestamp = Fraction(stamps[frame_index]["best_effort_timestamp"]) * Fraction(streams[0]["time_base"])
                source.update(frame_index=frame_index, timestamp_num=timestamp.numerator,
                              timestamp_den=timestamp.denominator)
                runner.run("ffmpeg", ["-nostdin", *_MOV, "-i", video, "-map", "0:v:0", "-an",
                    "-filter_threads", "1", "-vf", f"select=eq(n\\,{frame_index})", "-frames:v", "1",
                    "-fps_mode", "passthrough", "-c:v", "png", "-pix_fmt", "rgb24", "-threads", "1",
                    "-f", "image2", "-update", "1", png], cwd=directory, timeout=40, file_limit=MAX_REFERENCE_BYTES)
                _require(0 < png.stat().st_size <= MAX_REFERENCE_BYTES, "FRAME_MEDIA_UNAVAILABLE")
                return self.assets.ingest(png, asset_id="_continuity_frame", kind="image", provenance="derived_offline",
                    producer_node_id=FRAME_PRODUCER, metadata={"width": measured["width"], "height": measured["height"],
                    "schema_version": FRAME_SCHEMA, "source_frame": source})
        except (KeyError, IndexError, TypeError, OSError, MediaError, Conflict, ValueError) as error:
            if isinstance(error, ContinuityError):
                raise
            raise ContinuityError("FRAME_MEDIA_UNAVAILABLE",
                "Restore the verified shot and choose a supported decoded frame.") from None

    def _frame_origin(self, image, verified_sources):
        if image.producer_node_id != FRAME_PRODUCER:
            return None
        data = image.metadata
        _require(image.kind == "image" and image.provenance == "derived_offline"
                 and data.get("schema_version") == FRAME_SCHEMA, "FRAME_ORIGIN_UNVERIFIED")
        try:
            frame = data["source_frame"]
            source, original = self._completed_shot(frame["run_id"], frame["shot_id"])
            _require(set(frame) == (set(original) | {"frame_index", "timestamp_num", "timestamp_den"})
                and all(frame[k] == v for k, v in original.items())
                and type(frame["frame_index"]) is int and 0 <= frame["frame_index"] < source.metadata["frame_count"]
                and type(frame["timestamp_num"]) is int and type(frame["timestamp_den"]) is int
                and 0 < frame["timestamp_den"] <= 10**12 and abs(frame["timestamp_num"]) <= 10**12,
                "FRAME_ORIGIN_UNVERIFIED")
            if verified_sources is not None and source.revision_id not in verified_sources:
                self.assets.path(source, verify=True)
                verified_sources.add(source.revision_id)
        except (TypeError, KeyError, Conflict):
            raise ContinuityError("FRAME_ORIGIN_UNVERIFIED") from None
        return frame

    def _predecessor(self, source_binding, source_run):
        _require(type(source_run) is str and bool(_RUN.fullmatch(source_run)), "LINEAGE_SOURCE_UNAVAILABLE")
        source, binding = self.continuity._load(source_binding, "binding")
        try:
            revision = self.store.load_revision(source_run)
        except Conflict:
            raise ContinuityError("LINEAGE_SOURCE_UNAVAILABLE") from None
        _require(binding.get("policy") == POLICY and revision.manifest == binding.get("manifest")
            and revision.draft_digest == binding.get("manifest_digest"), "LINEAGE_SOURCE_MISMATCH",
            "Select the exact predecessor plan that produced the retained run.")
        return {"binding": _pin(source), "run_id": source_run, "execution_revision_id": revision.revision_id,
                "execution_digest": revision.digest}

    def register_lineage(self, *, source_binding, source_run, target_binding, principal):
        """Persist an explicit scoped continuation, bound to one exact reviewed target.

        Matching shot labels or even equal source manifests in another run are
        insufficient. Never infer this relation on behalf of a draft author.
        """
        authority = self.continuity._principal(principal)
        with self.continuity._review_lock():
            target = self._verify_current_binding_locked(target_binding)
            predecessor = self._predecessor(source_binding, source_run)
            return self._save_record("lineage", {"predecessor": predecessor,
                "target_binding": _pin(target.asset), "principal": authority})

    def _lineage(self, revision, binding):
        if revision is None:
            return None
        record, document = self._load_record(revision, "lineage")
        _require(document.get("target_binding") == _pin(binding.asset), "LINEAGE_TARGET_MISMATCH",
                 "Select continuation evidence for the exact target binding.")
        predecessor = document["predecessor"]
        observed = self._predecessor(predecessor["binding"]["revision_id"], predecessor["run_id"])
        _require(predecessor == observed, "LINEAGE_SOURCE_MISMATCH")
        return {"record": _pin(record), "predecessor": observed}

    def _graph(self, binding, *, lineage, verify_current):
        manifest, document = binding.manifest, binding.document
        _require(document.get("policy") == POLICY, "CONTINUITY_POLICY_CHANGED")
        shots = {s["id"]: s for s in manifest["shots"]}
        selected = {s["shot_id"]: s for s in document["shots"]}
        _require(shots.keys() == selected.keys(), "REPAIR_BINDING_INVALID")
        definitions = {a["id"]: a for a in manifest["assets"]}
        graph, cache = {}, {}
        verified_sources = set() if verify_current else None
        for shot_id, shot in shots.items():
            generation = shot["generation"]
            references = {r["asset_revision"]: r for r in selected[shot_id]["references"] if r["included"]}
            ordered, parents = [], set()
            for alias in generation["reference_asset_ids"]:
                definition = definitions[alias]
                revision_id = definition["revision_id"]
                decision = references.pop(revision_id, None)
                _require(decision is not None and decision["asset_sha256"] == definition["sha256"],
                         "REPAIR_BINDING_INVALID")
                approval_id = decision["approval_revision"]
                if approval_id not in cache:
                    approval, record = self.continuity._load(approval_id, "reference")
                    image = self.assets.get(revision_id)
                    _require(_same_pin(image, {"revision_id": revision_id, "sha256": definition["sha256"]})
                        and record["bible"] == document["bible"] and record["decision"] == "approved"
                        and all(record["media"].get(k) == v for k, v in _pin(image).items()),
                        "REPAIR_BINDING_INVALID")
                    cache[approval_id] = {"reference": _pin(image), "approval": _pin(approval),
                                          "source_frame": self._frame_origin(image, verified_sources)}
                reference = cache[approval_id]
                _require(reference["reference"]["revision_id"] == revision_id
                         and reference["reference"]["sha256"] == definition["sha256"], "REPAIR_BINDING_INVALID")
                ordered.append(reference)
                frame = reference["source_frame"]
                # Matching logical shot names are not lineage. Record a
                # transitive parent only for this exact authorized prior run
                # and precisely declared dependency. Other frames stay exact
                # external media pins, even when their shot IDs happen to match.
                if (frame and lineage and frame["run_id"] == lineage["predecessor"]["run_id"]
                        and frame["execution_revision_id"] == lineage["predecessor"]["execution_revision_id"]
                        and frame["shot_id"] in shots and frame["shot_id"] in shot["depends_on"]):
                    parents.add(frame["shot_id"])
            _require(not references, "REPAIR_BINDING_INVALID")
            entities = [{k: v for k, v in entity.items() if k != "between_appearances_change_keys"}
                        for entity in selected[shot_id]["entities"]]
            effective_request = {"prompt": shot["prompt"], "generation": generation, "references": ordered,
                "capability": document["capabilities"][generation["capability_id"]], "entities": entities}
            graph[shot_id] = {"conditioning_parents": sorted(parents), "references": ordered,
                              "request_digest": digest_json(effective_request)}
        _acyclic(graph)
        return graph

    def _report(self, previous_binding, current_binding, previous_lineage, proposed_lineage):
        asset, saved = self.continuity._load(previous_binding, "binding")
        # Old approvals can be revoked; historical proof must not be rewritten
        # to match current rights. Revalidate the proposed binding for action.
        before = ReferenceBinding(asset, canonical(saved))
        after = self._verify_current_binding_locked(current_binding)
        try:
            old_lineage = self._lineage(previous_lineage, before)
            new_lineage = self._lineage(proposed_lineage, after)
            old = self._graph(before, lineage=old_lineage, verify_current=False)
            new = self._graph(after, lineage=new_lineage, verify_current=True)
        except (Conflict, KeyError, TypeError, IndexError, RecursionError):
            raise ContinuityError("REPAIR_BINDING_INVALID") from None
        direct = {shot for shot in old.keys() | new.keys() if old.get(shot) != new.get(shot)}
        affected = set(direct)
        while downstream := {shot for graph in (old, new) for shot, dependency in graph.items()
                             if shot not in affected and affected.intersection(dependency["conditioning_parents"])}:
            affected.update(downstream)
        old_manifest, new_manifest = before.manifest, after.manifest
        export_stale = bool(affected) or any(old_manifest[k] != new_manifest[k]
            for k in ("timeline", "duration_policy", "audio"))
        result = {"policy": REPAIR_POLICY, "previous_binding": _pin(before.asset), "proposed_binding": _pin(after.asset),
            "previous_bible": before.document["bible"], "proposed_bible": after.document["bible"],
            "previous_lineage": old_lineage, "proposed_lineage": new_lineage,
            "before": old, "after": new, "directly_changed_shots": sorted(direct),
            "affected_shots": sorted(affected), "reassessment_required": sorted(affected & old.keys()),
            "rebuild_candidates": sorted(affected & new.keys()), "unchanged_shots": sorted((old.keys() & new.keys()) - affected),
            "export_reassessment_required": export_stale, "historical_evidence_rewritten": False,
            "quote": {"status": "unavailable", "reason": "REFERENCE_EXECUTION_UNQUALIFIED", "ceiling_cents": None},
            "requires_new_approval": True, "provider_dispatch_authorized": False}
        return {**result, "repair_set_digest": digest_json(result)}

    def save_impact(self, *, previous_binding, proposed_binding, previous_lineage=None, proposed_lineage=None):
        """Publish a single immutable impact record without changing run/ledger rows."""
        with self.continuity._review_lock():
            report = self._report(previous_binding, proposed_binding, previous_lineage, proposed_lineage)
            return self._save_record("repair", report)

    def verify_impact(self, repair_revision, *, expected_digest, proposed_binding, proposed_lineage=None):
        """Reject stale plans/rights; this is not approval, a cost quote, or admission."""
        with self.continuity._review_lock():
            return self._verify_impact_locked(repair_revision, expected_digest=expected_digest,
                proposed_binding=proposed_binding, proposed_lineage=proposed_lineage)

    def _verify_impact_locked(self, repair_revision, *, expected_digest, proposed_binding, proposed_lineage=None):
        """Recompute exact evidence; callers must already hold the continuity lock."""
        saved = self.read_impact(repair_revision)
        old, new = saved["previous_lineage"], saved["proposed_lineage"]
        _require(type(expected_digest) is str and bool(_SHA.fullmatch(expected_digest))
            and saved.get("repair_set_digest") == expected_digest
            and proposed_binding == saved["proposed_binding"]["revision_id"]
            and proposed_lineage == (new["record"]["revision_id"] if new else None),
            "REPAIR_PLAN_CHANGED", "Review the exact revised repair set and predecessor before proceeding.")
        observed = self._report(saved["previous_binding"]["revision_id"], proposed_binding,
            old["record"]["revision_id"] if old else None, proposed_lineage)
        _require(set(saved) == (set(observed) | {"schema_version", "scope"})
            and all(saved[k] == v for k, v in observed.items()), "REPAIR_PLAN_CHANGED")
        return saved


def _acyclic(graph):
    visiting, visited = set(), set()

    def visit(node):
        _require(node in graph and node not in visiting, "CONDITIONING_CYCLE")
        if node in visited:
            return
        visiting.add(node)
        for parent in graph[node]["conditioning_parents"]:
            visit(parent)
        visiting.remove(node)
        visited.add(node)

    for shot in graph:
        visit(shot)

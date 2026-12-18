"""Explicit measured editorial revisions over an existing run's source assets.

This service owns no provider, credential or spending authority. It preserves
whole original-rate utterances and accepts named editorial placements, never a
duration-to-shot-count formula. The ordinary strict timeline remains the final
measurement authority; its speech mismatch guard is not relaxed.
"""
from contextlib import contextmanager
from fractions import Fraction
import json
import re
import time
import unicodedata
import uuid

from ..db import Conflict
from .assets import AssetRevision, AssetStore
from .caption_alignment import compile_pinned_caption_timeline
from .execution import canonical, digest_json
from .quiet_join_execution import compile_ordinary_execution, quiet_join_mix_enabled, read_ordinary_revision
from .media_probe import MediaError, probe_audio, probe_video
from .plan_assessment import ENVELOPE, assess_offline_revision, policy_pin
from .registry import REGISTRY_VERSION, offline_profiles
from .speech import CAPTION_COMPILER_VERSION, matches_raw_speech
from .speech_execution import compile_pinned_speech, read_supported_revision
from .store import V3Store
from .timeline import compile_timeline


SCHEMA = "cutline.timing-revision.v1"
EDITOR_VERSION = "measured-editorial-revision-1"
MAX_DOCUMENT_BYTES = 1_048_576
MAX_PLANS = 128
MAX_PLANS_PER_RUN = 16
_REQUEST = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_RUN = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
_PLAN = re.compile(r"timing_plan_[a-f0-9]{32}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_ASSET_COLUMNS = "asset_id,revision_id,kind,sha256,size_bytes,relative_path,metadata_json,provenance,producer_node_id"
_DERIVED = ("compile:timeline", "render:video", "render:captions", "verify:export")


class TimingError(Exception):
    def __init__(self, status, code, message, *, details=()):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.details = list(details)


_TABLES = {
    "v3_timing_schema": """CREATE TABLE v3_timing_schema (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL CHECK(version=1),
        contract TEXT NOT NULL, scope TEXT NOT NULL)""",
    "v3_timing_plans": """CREATE TABLE v3_timing_plans (
        id TEXT PRIMARY KEY, parent_run_id TEXT NOT NULL REFERENCES v3_runs(id),
        request_id TEXT NOT NULL, request_digest TEXT NOT NULL, document_json TEXT NOT NULL,
        document_sha256 TEXT NOT NULL, created INTEGER NOT NULL,
        UNIQUE(parent_run_id,request_id))""",
}
_OBJECTS = {name: ("table", sql) for name, sql in _TABLES.items()}
for _table in _TABLES:
    for _action in ("UPDATE", "DELETE"):
        _name = _table + "_no_" + _action.lower()
        _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE {_action} ON {_table} "
                           "BEGIN SELECT RAISE(ABORT,'Timing history is immutable'); END")
    _collision = ("singleton=NEW.singleton" if _table == "v3_timing_schema" else
                  "id=NEW.id OR (parent_run_id=NEW.parent_run_id AND request_id=NEW.request_id)")
    _name = _table + "_no_replace"
    _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE INSERT ON {_table} "
        f"WHEN EXISTS (SELECT 1 FROM {_table} WHERE rowid=NEW.rowid OR {_collision}) "
        "BEGIN SELECT RAISE(ABORT,'Timing history cannot be replaced'); END")


def _sql(value):
    return " ".join(value.strip().rstrip(";").split())


SCHEMA_FINGERPRINT = digest_json({name: [kind, _sql(statement)] for name, (kind, statement) in _OBJECTS.items()})


def _fields(value, names):
    if type(value) is not dict or value.keys() != set(names):
        raise TimingError(400, "TIMING_FIELDS", "Use the supported timing fields; measurements, sources and authority are server-owned.")


def _text(value):
    return (isinstance(value, str) and 1 <= len(value.strip()) <= 600 and len(value) <= 600
            and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value))


def _integer(value, low=0):
    return type(value) is int and low <= value <= 1800


def _load(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError()
            result[key] = value
        return result
    if not isinstance(raw, str) or not 0 < len(raw) <= MAX_DOCUMENT_BYTES:
        raise ValueError()
    value = json.loads(raw, object_pairs_hook=pairs,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    if len(canonical(value).encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise ValueError()
    return value


class TimingService:
    """Server-authenticated, explicit local revision service; no automatic edits."""

    def __init__(self, store: V3Store, *, admission=None, quiet_join_enabled=False):
        if type(store) is not V3Store:
            raise TypeError("A trusted authenticated V3Store is required.")
        self.store, self.scope, self.admission = store, store.scope, admission
        self.quiet_join_enabled = quiet_join_enabled is True and self.scope.account_id == "owner"
        self.assets = AssetStore(store)
        self.scope_json = canonical(self.scope.to_dict())
        with self.store.tx() as cx:
            self._schema(cx, initialize=True)

    def _schema(self, cx, *, initialize=False):
        found = {r["name"]: (r["type"], _sql(r["sql"] or "")) for r in cx.execute(
            "SELECT name,type,sql FROM sqlite_master WHERE (name GLOB 'v3_timing_*' OR tbl_name GLOB 'v3_timing_*') "
            "AND name NOT LIKE 'sqlite_autoindex_%'")}
        if not found and initialize:
            for _, statement in _OBJECTS.values():
                cx.execute(statement)
            cx.execute("INSERT INTO v3_timing_schema VALUES (1,1,?,?)", (SCHEMA, self.scope_json))
        elif found != {n: (k, _sql(s)) for n, (k, s) in _OBJECTS.items()}:
            raise TimingError(409, "TIMING_SCHEMA_HOLD", "Saved timing history is incomplete or unsupported. Restore compatible history.")
        rows = cx.execute("SELECT singleton,version,contract,scope FROM v3_timing_schema").fetchall()
        if len(rows) != 1 or tuple(rows[0]) != (1, 1, SCHEMA, self.scope_json):
            raise TimingError(409, "TIMING_SCHEMA_HOLD", "Saved timing history has an unsupported version or scope.")

    @contextmanager
    def _tx(self, write=False):
        with self.store.tx(write) as cx:
            self._schema(cx)
            yield cx

    @staticmethod
    def _request(data):
        _fields(data, ("request_id", "parent_execution_digest", "reason", "video", "silence"))
        if not isinstance(data["request_id"], str) or not _REQUEST.fullmatch(data["request_id"]):
            raise TimingError(400, "TIMING_REQUEST_ID", "Use a bounded revision request identifier.")
        if not isinstance(data["parent_execution_digest"], str) or not _DIGEST.fullmatch(data["parent_execution_digest"]):
            raise TimingError(400, "TIMING_PARENT", "Select the exact saved parent execution revision.")
        if not _text(data["reason"]):
            raise TimingError(400, "TIMING_REASON", "Record a bounded editorial reason for this revision.")
        for track, maximum in (("video", 24), ("silence", 32)):
            entries = data[track]
            if type(entries) is not list or not (1 if track == "video" else 0) <= len(entries) <= maximum:
                raise TimingError(400, "TIMING_COUNT", "Use bounded named video and intentional-silence decisions.")
            seen = set()
            for item in entries:
                _fields(item, ("placement_id", "duration_frames", "reason", "source_in_frame") if track == "video" else
                        ("placement_id", "duration_frames", "reason"))
                key = item["placement_id"]
                if (not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", key)
                        or key in seen or not _integer(item["duration_frames"], 1) or not _text(item["reason"])
                        or (track == "video" and not _integer(item["source_in_frame"]))):
                    raise TimingError(400, "TIMING_PLACEMENT", "Each named placement needs a unique ID, integer-frame bounds and an editorial reason.")
                seen.add(key)
        return data

    @staticmethod
    def _read_edit_revision(document):
        # Add only the versioned offline caption fixture family. The ordinary
        # compiler remains the authority for earlier retained edit documents.
        if type(document) is dict and document.get("compiler_version") == CAPTION_COMPILER_VERSION:
            return read_supported_revision(document)
        return read_ordinary_revision(document)

    def _parent(self, cx, run_id, expected_digest=None):
        if not isinstance(run_id, str) or not _RUN.fullmatch(run_id):
            raise TimingError(404, "TIMING_PARENT_UNAVAILABLE", "The parent run is unavailable in this workspace.")
        row = cx.execute("SELECT * FROM v3_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise TimingError(404, "TIMING_PARENT_UNAVAILABLE", "The parent run is unavailable in this workspace.")
        saved = cx.execute("SELECT document,digest FROM v3_execution_revisions WHERE id=?", (row["revision_id"],)).fetchone()
        try:
            revision = self._read_edit_revision(_load(saved["document"]))
            expected_digest = revision.digest if expected_digest is None else expected_digest
            if (revision.scope != self.scope or revision.digest != expected_digest
                    or row["request_digest"] != expected_digest or saved["digest"] != expected_digest):
                raise ValueError()
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            raise TimingError(409, "TIMING_PARENT_CHANGED", "The selected parent execution is changed or unsupported. Select its current intact history.") from None
        rows = {r["node_id"]: r for r in cx.execute("SELECT * FROM v3_nodes WHERE run_id=?", (run_id,))}
        if set(rows) != {n.node_id for n in revision.nodes}:
            raise TimingError(409, "TIMING_PARENT_CHANGED", "The saved parent graph is incomplete.")
        if (row["cancel_requested"] or row["state"] not in ("hold", "review")
                or any(r["state"] in ("running", "dispatching", "accepted", "uncertain") for r in rows.values())):
            raise TimingError(409, "TIMING_PARENT_HOLD", "Finish or reconcile the original run before revising timing; cancellation and uncertain work remain held.")
        assets = {}
        for node in revision.nodes:
            current = rows[node.node_id]
            if current["kind"] != node.kind or current["request_digest"] != digest_json(node.to_dict()):
                raise TimingError(409, "TIMING_PARENT_CHANGED", "The saved parent node no longer matches its original execution.")
            if node.kind not in ("video", "audio"):
                continue
            if current["state"] != "done" or not current["asset_revision_id"]:
                raise TimingError(409, "TIMING_SOURCES_INCOMPLETE", "Retain every original video and narration source before revising this edit.")
            record = cx.execute("SELECT " + _ASSET_COLUMNS + " FROM v3_assets WHERE revision_id=?",
                                (current["asset_revision_id"],)).fetchone()
            if record is None:
                raise TimingError(409, "TIMING_SOURCE_UNAVAILABLE", "An original source revision is unavailable. Restore its original bytes.")
            asset = AssetRevision(**dict(record))
            producer = cx.execute("SELECT t.run_id,t.node_id,t.revision_id FROM v3_assets a "
                                  "JOIN v3_attempts t ON t.id=a.producer_attempt_id WHERE a.revision_id=?",
                                  (asset.revision_id,)).fetchone()
            explicit = node.request.get("source_revision_id") == asset.revision_id
            if (asset.kind != node.artifact_kind or (not explicit and
                    (producer is None or tuple(producer) != (run_id, node.node_id, revision.revision_id)
                     or asset.asset_id != node.asset_id or asset.producer_node_id != node.node_id))):
                raise TimingError(409, "TIMING_SOURCE_BINDING", "An original source does not belong to the selected parent execution.")
            if revision.compiler_version == CAPTION_COMPILER_VERSION and node.kind == "audio":
                try:
                    verified = matches_raw_speech(asset, node.request["speech"])
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    verified = False
                if not verified:
                    raise TimingError(409, "TIMING_SPEECH_BINDING", "The saved narration does not match its original pinned speech request.")
            assets[node.asset_id] = asset
        return revision, assets

    @staticmethod
    def _inventory(assets):
        return {name: {"revision_id": a.revision_id, "sha256": a.sha256, "kind": a.kind,
                       "size_bytes": a.size_bytes, "metadata_digest": digest_json(a.metadata),
                       "provenance": a.provenance, "producer_node_id": a.producer_node_id}
                for name, a in sorted(assets.items())}

    def inputs(self, run_id):
        """Read the actual retained source bounds before choosing an edit."""
        with self._tx() as cx:
            parent, assets = self._parent(cx, run_id)
        manifest = parent.manifest
        definitions = {a["id"]: a for a in manifest["audio"]}
        shots = {s["id"]: s for s in manifest["shots"]}
        result = {"schema_version": SCHEMA, "editor_version": EDITOR_VERSION, "run_id": run_id,
                  "parent_execution_digest": parent.digest, "duration_policy": manifest["duration_policy"],
                  "original_timeline": manifest["timeline"], "sources": self._inventory(assets),
                  "video": [], "audio": [], "provider_dispatch_authorized": False,
                  "production_qualified": False, "requires_explicit_editorial_decisions": True}
        try:
            for track in ("video", "audio"):
                for entry in manifest["timeline"][track]:
                    logical = entry["shot_id"] if track == "video" else entry["audio_id"]
                    if track == "audio" and definitions[logical]["kind"] == "silence":
                        result[track].append({"placement_id": entry["id"], "kind": "silence",
                                              "duration_frames": entry["duration_frames"], "explicit_decision_required": True})
                        continue
                    asset = assets[logical]
                    path = self.assets.path(asset, verify=True)
                    measured = probe_video(path) if track == "video" else probe_audio(path)
                    fields = (("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den")
                              if track == "video" else ("sample_rate", "sample_count", "channels", "sample_width"))
                    if any(asset.metadata.get(key) != measured[key] for key in fields):
                        raise TimingError(409, "TIMING_MEASUREMENT_CHANGED", "Original source bytes disagree with their saved measurements.")
                    if track == "video":
                        frames = Fraction(measured["duration_num"] * 30, measured["duration_den"])
                        result[track].append({"placement_id": entry["id"], "shot_id": logical,
                            "purpose": shots[logical]["purpose"], "scene_id": shots[logical]["scene_id"],
                            "available_frames_num": frames.numerator, "available_frames_den": frames.denominator,
                            "original_request_frames": shots[logical]["generation"]["duration_frames"],
                            "original_placement": entry})
                    else:
                        alignment = asset.metadata.get("alignment")
                        result[track].append({"placement_id": entry["id"], "audio_id": logical,
                            "kind": "narration", "sample_count": measured["sample_count"], "sample_rate": measured["sample_rate"],
                            "window_frames": -(-(measured["sample_count"] * 30) // measured["sample_rate"]),
                            "alignment": alignment, "word_alignment": False, "original_placement": entry})
        except MediaError as error:
            raise TimingError(409, error.code, str(error), details=[error.to_dict()]) from None
        except (Conflict, OSError):
            raise TimingError(409, "TIMING_SOURCE_UNAVAILABLE", "Restore the original measured sources before making timing decisions.") from None
        with self._tx() as cx:
            _, current = self._parent(cx, run_id, parent.digest)
            if self._inventory(current) != result["sources"]:
                raise TimingError(409, "TIMING_SOURCE_CHANGED", "The original source inventory changed during measurement.")
        return result

    def _compile(self, run_id, parent, assets, data):
        """Only editorial placements change; source definitions/purchases persist."""
        # Before any byte probe: source definitions, transcript and retained
        # source inventory are fixed across this editorial revision. This same
        # method runs on fresh prepare and validation at fresh admission. Both
        # routes (generic/Director edit) retain their earlier same-ID replay.
        assessment = assess_offline_revision(parent, ENVELOPE, bound_sources=assets)
        if assessment is None:
            raise TimingError(409, "TIMING_HISTORY_HOLD", "The saved parent needs its supported planning policy.")
        if assessment["issues"]:
            raise TimingError(422, "TIMING_PLAN_INVALID", "The retained sources exceed the current local planning envelope.",
                              details=assessment["issues"])
        manifest = parent.manifest
        before = parent.manifest
        video = {e["placement_id"]: e for e in data["video"]}
        silence = {e["placement_id"]: e for e in data["silence"]}
        definitions = {a["id"]: a for a in manifest["audio"]}
        if set(video) != {e["id"] for e in manifest["timeline"]["video"]} or set(silence) != {
                e["id"] for e in manifest["timeline"]["audio"] if definitions[e["audio_id"]]["kind"] == "silence"}:
            raise TimingError(422, "TIMING_PLACEMENT_SET", "Decide every original visual and silence placement by ID; this workflow cannot add, remove or reorder story coverage.")
        adjustments, samples = [], {}
        cursor = 0
        for entry in manifest["timeline"]["audio"]:
            definition = definitions[entry["audio_id"]]
            original = dict(entry)
            if definition["kind"] == "narration":
                asset = assets[definition["id"]]
                measured = probe_audio(self.assets.path(asset, verify=True))
                fields = ("sample_count", "sample_rate", "channels", "sample_width")
                if any(asset.metadata.get(key) != measured[key] for key in fields):
                    raise TimingError(409, "TIMING_MEASUREMENT_CHANGED", "Original speech bytes disagree with their saved measurements.")
                frames = -(-(measured["sample_count"] * 30) // measured["sample_rate"])
                if not _integer(frames, 1):
                    raise TimingError(422, "TIMING_SPEECH_LENGTH", "The whole original utterance exceeds the supported edit. Review the creative plan without purchasing another take automatically.")
                definition["measured_duration_frames"] = frames
                reason = "Retain the complete original-rate utterance; ceil its measured samples to the next 30 fps boundary."
                rounding = Fraction(frames, 30) - Fraction(measured["sample_count"], measured["sample_rate"])
                samples[definition["id"]] = {"sample_count": measured["sample_count"], "sample_rate": measured["sample_rate"],
                    "window_frames": frames, "rounding_num": rounding.numerator, "rounding_den": rounding.denominator,
                    "alignment_precision": "utterance_window", "word_alignment": False,
                    "retained_alignment_evidence": asset.metadata.get("alignment")}
            else:
                frames = silence[entry["id"]]["duration_frames"]
                definition["planned_duration_frames"] = frames
                definition["measured_duration_frames"] = None
                reason = silence[entry["id"]]["reason"]
            entry.update(start_frame=cursor, duration_frames=frames, source_in_frame=0)
            cursor += frames
            adjustments.append({"track": "audio", "placement_id": entry["id"], "source_id": entry["audio_id"],
                                "before": original, "after": dict(entry), "reason": reason})
        audio_end = cursor
        cursor = 0
        for entry in manifest["timeline"]["video"]:
            original, decision = dict(entry), video[entry["id"]]
            entry.update(start_frame=cursor, duration_frames=decision["duration_frames"], source_in_frame=decision["source_in_frame"])
            cursor += entry["duration_frames"]
            adjustments.append({"track": "video", "placement_id": entry["id"], "source_id": entry["shot_id"],
                                "before": original, "after": dict(entry), "reason": decision["reason"]})
        if cursor != audio_end:
            raise TimingError(422, "TIMING_COVERAGE_MISMATCH", "The explicit visual edit and whole measured utterances do not cover the same length. Revise motivated video placements or explicitly declared silence; no filler or source purchase was added.",
                              details=[{"video_frames": cursor, "audio_frames": audio_end, "difference_frames": cursor-audio_end}])
        policy = manifest["duration_policy"]
        if not 450 <= cursor <= min(1800, policy["maximum_frames"]) or (policy["minimum_frames"] is not None and cursor < policy["minimum_frames"]):
            raise TimingError(422, "TIMING_DURATION_POLICY", "The measured edit violates the original optional minimum or hard maximum. Revise the creative plan explicitly; the target is not a cap.",
                              details=[{"duration_frames": cursor, "duration_policy": policy}])
        manifest["timeline"]["duration_frames"] = cursor
        manifest["revision_id"] = "timing_" + digest_json({"parent": parent.digest, "request": data,
                                                         "sources": self._inventory(assets)})[:32]
        bindings = {name: asset.revision_id for name, asset in assets.items()}
        pinned_captions = parent.compiler_version == CAPTION_COMPILER_VERSION
        compile_kwargs = {"capabilities": offline_profiles(), "scope": self.scope, "asset_bindings": bindings}
        compilation = (compile_pinned_speech(canonical(manifest), caption_evidence=True, **compile_kwargs)
                       if pinned_captions else compile_ordinary_execution(canonical(manifest),
                           quiet_joins=quiet_join_mix_enabled(parent), **compile_kwargs))
        if not compilation.valid:
            raise TimingError(422, "TIMING_PLAN_INVALID", "The editorial revision is not feasible under the original sources and supported offline contract.",
                              details=[issue.to_dict() for issue in compilation.issues])
        if pinned_captions:
            compiled, _ = compile_pinned_caption_timeline(compilation.revision, assets=assets, asset_store=self.assets)
        else:
            compiled = compile_timeline(manifest, assets=assets, asset_store=self.assets)
        # Original source generation requests and transcript text remain unchanged.
        if (before["shots"] != manifest["shots"] or before["duration_policy"] != manifest["duration_policy"]
                or any({k: a[k] for k in ("id", "kind", "text", "depends_on")} !=
                       {k: b[k] for k in ("id", "kind", "text", "depends_on")}
                       for a, b in zip(before["audio"], manifest["audio"]))):
            raise TimingError(409, "TIMING_SOURCE_INTENT", "A timing revision cannot change original source intent or duration policy.")
        return {"schema_version": SCHEMA, "editor_version": EDITOR_VERSION, "scope": self.scope.to_dict(),
                "assessment_pin": policy_pin(REGISTRY_VERSION, ENVELOPE),
                "parent": {"run_id": run_id, "execution_revision_id": parent.revision_id,
                           "execution_digest": parent.digest, "manifest_digest": digest_json(before)},
                "request": data, "sources": self._inventory(assets), "speech_measurements": samples,
                "execution": compilation.revision.to_dict(), "timeline": compiled.to_dict(), "timeline_digest": compiled.digest,
                "adjustments": adjustments,
                "invalidation": {"derived_nodes": list(_DERIVED),
                    "reused_source_nodes": [n.node_id for n in parent.nodes if n.kind in ("video", "audio")],
                    "local_silence_nodes": [n.node_id for n in parent.nodes if n.kind == "silence"],
                    "historical_outputs_preserved": True, "prior_reviews_apply_to_new_export": False},
                "cost": {"provider_calls": 0, "is_paid_quote": False, "original_quotes_unchanged": True,
                         "local_resource_cost": "not_metered", "live_requote_required_before_any_future_purchase": True},
                "provider_dispatch_authorized": False, "production_qualified": False}

    def _record(self, cx, plan_id):
        if not isinstance(plan_id, str) or not _PLAN.fullmatch(plan_id):
            raise TimingError(404, "TIMING_PLAN_UNAVAILABLE", "The timing plan is unavailable in this workspace.")
        row = cx.execute("SELECT * FROM v3_timing_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            raise TimingError(404, "TIMING_PLAN_UNAVAILABLE", "The timing plan is unavailable in this workspace.")
        try:
            document = _load(row["document_json"])
            if (digest_json(document) != row["document_sha256"] or document["schema_version"] != SCHEMA
                    or document["editor_version"] != EDITOR_VERSION or document["scope"] != self.scope.to_dict()
                    or document["parent"]["run_id"] != row["parent_run_id"]
                    or document["request"]["request_id"] != row["request_id"]
                    or digest_json(self._request(document["request"])) != row["request_digest"]
                    or document["provider_dispatch_authorized"] is not False or document["production_qualified"] is not False):
                raise ValueError()
            revision = self._read_edit_revision(document["execution"])
            if revision.scope != self.scope:
                raise ValueError()
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, TimingError):
            raise TimingError(409, "TIMING_HISTORY_HOLD", "The saved timing proposal is inconsistent. Restore its original history.") from None
        return row, document

    def _validate_current(self, document):
        with self._tx() as cx:
            parent, assets = self._parent(cx, document["parent"]["run_id"], document["parent"]["execution_digest"])
        if self._inventory(assets) != document["sources"]:
            raise TimingError(409, "TIMING_SOURCE_CHANGED", "The original source inventory changed. Restore it before admitting this proposal.")
        rebuilt = self._compile(document["parent"]["run_id"], parent, assets, document["request"])
        if "assessment_pin" not in document:
            # Retained predecessor format: apply today's gate without rewriting
            # the immutable document, then compare every original field.
            rebuilt.pop("assessment_pin")
        elif rebuilt["assessment_pin"] != document["assessment_pin"]:
            raise TimingError(409, "TIMING_POLICY_CHANGED", "Prepare a new edit under the current offline work envelope.")
        if canonical(rebuilt) != canonical(document):
            raise TimingError(409, "TIMING_HISTORY_HOLD", "The saved timing decision no longer matches its original request and measured sources.")
        return parent, assets

    @staticmethod
    def _public(row, document, *, replayed=False, current=True, hold=None):
        return {"plan_id": row["id"], "created_at": row["created"], "replayed": replayed,
                "current_binding": current, "hold_reason": hold,
                "proposal_digest": row["document_sha256"], **document}

    def get(self, plan_id, *, replayed=False):
        with self._tx() as cx:
            row, document = self._record(cx, plan_id)
        try:
            self._validate_current(document)
        except (TimingError, MediaError, Conflict, OSError) as error:
            return self._public(row, document, replayed=replayed, current=False,
                                hold=getattr(error, "code", "TIMING_SOURCE_UNAVAILABLE"))
        return self._public(row, document, replayed=replayed)

    def history(self, run_id):
        with self._tx() as cx:
            if not isinstance(run_id, str) or not _RUN.fullmatch(run_id) or cx.execute("SELECT 1 FROM v3_runs WHERE id=?", (run_id,)).fetchone() is None:
                raise TimingError(404, "TIMING_PARENT_UNAVAILABLE", "The parent run is unavailable in this workspace.")
            plans = [r[0] for r in cx.execute("SELECT id FROM v3_timing_plans WHERE parent_run_id=? ORDER BY created,rowid", (run_id,))]
            summaries = []
            for plan_id in plans:
                row, document = self._record(cx, plan_id)
                summaries.append({"plan_id": plan_id, "created_at": row["created"], "request_id": row["request_id"],
                    "proposal_digest": row["document_sha256"], "parent_execution_digest": document["parent"]["execution_digest"],
                    "execution_digest": document["execution"]["digest"], "duration_frames": document["timeline"]["duration_frames"],
                    "binding_status": "not_checked", "provider_dispatch_authorized": False, "production_qualified": False})
        # A list read never re-probes every retained source for every proposal.
        # Selecting a proposal or admitting it performs current binding checks.
        return {"run_id": run_id, "plans": summaries,
                "provider_dispatch_authorized": False, "production_qualified": False}

    def preview(self, run_id, data):
        data = self._request(data)
        request_digest = digest_json(data)
        with self._tx() as cx:
            previous = cx.execute("SELECT id,request_digest FROM v3_timing_plans WHERE parent_run_id=? AND request_id=?",
                                  (run_id, data["request_id"])).fetchone()
            if previous is None:
                parent, assets = self._parent(cx, run_id, data["parent_execution_digest"])
                if quiet_join_mix_enabled(parent) and not self.quiet_join_enabled:
                    raise TimingError(409, "QUIET_JOIN_PROFILE_DISABLED",
                                      "Re-enable the private audio profile before creating a new timing edit.")
        if previous is not None:
            if previous["request_digest"] != request_digest:
                raise TimingError(409, "TIMING_REPLAY_CONFLICT", "This revision identifier already belongs to different editorial decisions.")
            return self.get(previous["id"], replayed=True)
        try:
            document = self._compile(run_id, parent, assets, data)
        except MediaError as error:
            raise TimingError(422, error.code, str(error), details=[error.to_dict()]) from None
        except (Conflict, OSError):
            raise TimingError(409, "TIMING_SOURCE_UNAVAILABLE", "An original source is unavailable. Restore it without purchasing another take.") from None
        encoded = canonical(document)
        if len(encoded.encode("utf-8")) > MAX_DOCUMENT_BYTES:
            raise TimingError(422, "TIMING_DOCUMENT_LIMIT", "The measured proposal exceeds the supported evidence size.")
        plan_id, created = "timing_plan_" + uuid.uuid4().hex, int(time.time())
        with self._tx(True) as cx:
            current, current_assets = self._parent(cx, run_id, data["parent_execution_digest"])
            if current.digest != parent.digest or self._inventory(current_assets) != document["sources"]:
                raise TimingError(409, "TIMING_SOURCE_CHANGED", "The original source inventory changed while this proposal was measured.")
            previous = cx.execute("SELECT id,request_digest FROM v3_timing_plans WHERE parent_run_id=? AND request_id=?",
                                  (run_id, data["request_id"])).fetchone()
            if previous is not None:
                if previous["request_digest"] != request_digest:
                    raise TimingError(409, "TIMING_REPLAY_CONFLICT", "This revision identifier already belongs to different editorial decisions.")
                plan_id = previous["id"]
            else:
                if (cx.execute("SELECT count(*) FROM v3_timing_plans").fetchone()[0] >= MAX_PLANS
                        or cx.execute("SELECT count(*) FROM v3_timing_plans WHERE parent_run_id=?", (run_id,)).fetchone()[0] >= MAX_PLANS_PER_RUN):
                    raise TimingError(429, "TIMING_HISTORY_LIMIT", "This workspace reached its retained timing-proposal limit. Preserve existing history for review.")
                cx.execute("INSERT INTO v3_timing_plans VALUES (?,?,?,?,?,?,?)", (plan_id, run_id, data["request_id"],
                           request_digest, encoded, digest_json(document), created))
        return self.get(plan_id, replayed=previous is not None)

    def admit(self, plan_id, data, *, lineage_precondition=None):
        """Admit an edit; optional trusted lineage work shares the transaction.

        Public request fields cannot supply this hook. Direct timing callers
        omit it and retain their existing behavior and historical replay rules.
        """
        _fields(data, ("request_id", "confirmed_offline"))
        if not isinstance(data["request_id"], str) or not _REQUEST.fullmatch(data["request_id"]):
            raise TimingError(400, "TIMING_REQUEST_ID", "Use a bounded admission request identifier.")
        if data["confirmed_offline"] is not True:
            raise TimingError(409, "TIMING_OFFLINE_CONSENT", "Explicitly confirm this local edit over retained sources.")
        with self._tx() as cx:
            row, document = self._record(cx, plan_id)
        revision = self._read_edit_revision(document["execution"])
        previous = self.store.lookup_request(data["request_id"])
        if previous:
            if previous["request_digest"] != revision.digest:
                raise TimingError(409, "TIMING_SUBMISSION_CONFLICT", "This admission identifier belongs to a different execution revision.")
            return {"id": previous["id"], "plan_id": plan_id, "replayed": True,
                    "provider_dispatch_authorized": False, "production_qualified": False}
        if quiet_join_mix_enabled(revision) and not self.quiet_join_enabled:
            raise TimingError(409, "QUIET_JOIN_PROFILE_DISABLED",
                              "Re-enable the private audio profile before admitting this timing edit.")
        try:
            self._validate_current(document)
        except MediaError as error:
            raise TimingError(409, error.code, str(error), details=[error.to_dict()]) from None
        except (Conflict, OSError):
            raise TimingError(409, "TIMING_SOURCE_UNAVAILABLE", "Restore the original measured sources before admitting this revision.") from None
        if self.admission is None:
            raise TimingError(503, "ADMISSION_UNAVAILABLE", "The shared queue authority is unavailable; no revised run was queued.")
        def precondition(cx):
            self._schema(cx)
            saved, current_document = self._record(cx, plan_id)
            _, assets = self._parent(cx, document["parent"]["run_id"], document["parent"]["execution_digest"])
            if saved["document_sha256"] != row["document_sha256"] or current_document != document or self._inventory(assets) != document["sources"]:
                raise TimingError(409, "TIMING_SOURCE_CHANGED", "The original timing proposal or source inventory changed before admission.")
            if lineage_precondition is not None:
                lineage_precondition(cx)
        with self.admission(data["request_id"], revision.digest, new_run=True) as ticket:
            run_id = self.store.create(revision, request_id=data["request_id"], precondition=precondition)
            ticket.confirm(run_id=run_id, active=True)
        return {"id": run_id, "plan_id": plan_id, "replayed": False,
                "provider_dispatch_authorized": False, "production_qualified": False}

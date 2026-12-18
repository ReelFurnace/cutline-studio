"""Read-only factual diagnostics for a verified private offline Review.

A retained sidecar can show its own literal cue. It does not prove the
narration, rendered pixels, truth of a claim or that a human watched a film.
This module has no route, enrollment, source authority or write operation.
"""
from dataclasses import dataclass
from fractions import Fraction
import os
import re
import sqlite3
from typing import Literal

from ..db import Conflict
from .director_execution import DirectorExecution, LineageError
from .director_journal import JournalError
from .execution import COMPILER_VERSION, ExecutionRevision, TrustedScope, digest_json
from .factual_retained_reads import read_sealed_bytes, verify_sealed_bytes
from .media_probe import MediaError
from .review_service import ReviewError, ReviewService, _load
from .timeline import validate_timeline, webvtt


SCHEMA = "cutline.factual-diagnostic.v1"
CAPTION_METHOD = "exact_retained_ordinary_webvtt.v1"
_MAX_DOCUMENT = 262_144
_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_OWNER = TrustedScope("owner", "default")
_STARTUP = object()
Hold = Literal[
    "PRIVATE_REVIEW_UNAVAILABLE", "PRIVATE_REVIEW_STALE", "DIRECT_NONFICTION_LINEAGE_UNAVAILABLE",
    "DECLARED_CLAIM_UNAVAILABLE", "CAPTION_LOCUS_UNAVAILABLE", "SOURCE_AND_OBSERVED_MEDIA_UNASSESSED",
]


@dataclass(frozen=True)
class CaptionLocus:
    kind: Literal["retained_caption"]
    method: str
    cue_id: str
    shot_id: str
    placement_id: str
    caption_revision_id: str
    caption_sha256: str
    render_revision_id: str
    render_sha256: str
    video_source_revision_id: str
    video_source_sha256: str
    start_frame: int
    end_frame: int
    start_ms: int
    end_ms: int
    caption_text_equals_declared_claim_after_cue_wrap_normalization: Literal[True] = True


@dataclass(frozen=True)
class FactualDiagnostic:
    gate: Hold
    bound_claim_sha256: str | None = None
    caption: CaptionLocus | None = None
    schema_version: str = SCHEMA
    status: Literal["inconclusive"] = "inconclusive"
    source_status: Literal["not_assessed"] = "not_assessed"
    spoken_status: Literal["not_assessed"] = "not_assessed"
    on_screen_status: Literal["not_assessed"] = "not_assessed"
    depicted_event_status: Literal["not_assessed"] = "not_assessed"
    human_review: Literal[False] = False
    quality_accepted: Literal[False] = False
    production_qualified: Literal[False] = False
    provider_dispatch_authorized: Literal[False] = False


def _one(values):
    value, = tuple(values)
    return value


def _verified_bytes(reader, pin, logical, kind):
    asset = reader.assets.get(pin["revision_id"])
    if (asset.asset_id != logical or asset.kind != kind or asset.provenance != pin["provenance"]
            or asset.sha256 != pin["sha256"] or asset.size_bytes != pin["size_bytes"]
            or not 0 < asset.size_bytes <= _MAX_DOCUMENT):
        raise ValueError("Saved media revision unavailable.")
    return read_sealed_bytes(reader.assets, asset, limit=_MAX_DOCUMENT)


_OUTPUT_KIND = {"_render": "video", "_verification": "json", "_timeline": "json", "_captions": "captions"}


def _review_record(reader, cx, run_id, session_id):
    # Do not call the legacy current/binding file-path readers. Check only the
    # existing scoped immutable Review row; restrict to ordinary WebVTT before
    # calling _saved_binding, whose ordinary branch consumes no files.
    reader._schema(cx)
    session = reader._session(cx, run_id, session_id)
    check = _load(session["binding_json"])
    if "long_silent_proof" in check or "caption_delivery" in check:
        raise ValueError("Unsupported Review profile.")
    binding = reader._saved_binding(cx, session)
    if not session["created"] <= reader._now() < session["expires"]:
        raise ReviewError(409, "REVIEW_SESSION_EXPIRED", "The scoped review expired.")
    run = reader._run(cx, run_id)
    if (run["state"] != "review" or run["cancel_requested"] or binding["technical_status"] != "pass"
            or run["revision_id"] != binding["execution_revision_id"] or run["request_digest"] != binding["execution_digest"]):
        raise ReviewError(409, "REVIEW_STALE", "The saved review does not match the current run.")
    return session, binding


def _retained_snapshot(reader, cx, binding, revision):
    # Enforce the pinned identity for all nodes and for each completed output.
    # A completed historical artifact from another attempt/run cannot stand in
    # for the currently retained Review export.
    if (revision.compiler_version != COMPILER_VERSION or revision.scope != reader.scope
            or revision.revision_id != binding["execution_revision_id"] or revision.digest != binding["execution_digest"]
            or digest_json(revision.manifest) != binding["manifest_sha256"]):
        raise ValueError("Wrong saved execution.")
    run_id = binding["run_id"]
    rows = {row["node_id"]: row for row in reader.store._verified_graph_rows(cx, run_id)}
    actual = {}
    for node in revision.nodes:
        row = rows[node.node_id]
        asset = reader.assets.get(row["asset_revision_id"])
        if row["state"] != "done" or asset.kind != node.artifact_kind:
            raise ValueError("Missing finished graph node.")
        actual[node.asset_id] = asset
        if node.asset_id not in _OUTPUT_KIND:
            continue
        pin = binding["artifacts"][node.asset_id]
        if pin != {"revision_id": asset.revision_id, "sha256": asset.sha256,
                   "size_bytes": asset.size_bytes, "provenance": asset.provenance} or asset.asset_id != node.asset_id:
            raise ValueError("Wrong current derived media pin.")
        producer = cx.execute(
            "SELECT t.id FROM v3_assets a JOIN v3_attempts t "
            "ON t.id=a.producer_attempt_id AND t.asset_revision_id=a.revision_id "
            "WHERE a.revision_id=? AND a.producer_node_id=t.node_id AND t.state='completed' "
            "AND t.transport='local' AND t.run_id=? AND t.revision_id=? AND t.node_id=?",
            (asset.revision_id, run_id, revision.revision_id, node.node_id)).fetchone()
        if producer is None:
            raise ValueError("Derived export custody mismatch.")
    pins = binding["artifacts"]
    render = actual["_render"]
    verify_sealed_bytes(reader.assets, render)
    timeline = validate_timeline(_load(_verified_bytes(reader, pins["_timeline"], "_timeline", "json"),
                                       limit=_MAX_DOCUMENT))
    verified = _load(_verified_bytes(reader, pins["_verification"], "_verification", "json"), limit=_MAX_DOCUMENT)
    sidecar = _verified_bytes(reader, pins["_captions"], "_captions", "captions")
    # Only the default ordinary measured compiler was admitted above. Match
    # exact output proof, playback frame count, and actual retained captions.
    frames = timeline["duration_frames"]
    video_fields = ("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den")
    measured = verified["video"]
    timeline_digest = digest_json(timeline)
    if (verified["schema_version"] != "cutline.media-verification.v1" or verified["technical_status"] != "pass"
            or verified["artifact_sha256"] != render.sha256 or verified["timeline_digest"] != timeline_digest
            or render.metadata["timeline_digest"] != timeline_digest
            or actual["_verification"].metadata["technical_status"] != "pass"
            or sidecar != webvtt(timeline).encode("utf-8")
            or frames != binding["context"]["frames"]
            or tuple(measured[k] for k in video_fields[:5]) != (720, 1280, 30, 1, frames)
            or any(render.metadata.get(k) != measured[k] for k in video_fields)
            or any(verified[k] != timeline[k] or binding[k] != timeline[k] for k in ("source_revisions", "source_hashes"))
            or verified["captions"]["status"] != timeline["caption_status"]
            or "caption_delivery" in actual["_captions"].metadata
            or "pinned_caption_evidence" in actual["_timeline"].metadata):
        raise ValueError("Retained technical evidence did not match the bound export.")
    if any(actual[logical].revision_id != asset_revision or actual[logical].sha256 != timeline["source_hashes"][logical]
           for logical, asset_revision in timeline["source_revisions"].items()):
        raise ValueError("Retained source revision mismatch.")
    return timeline


def _caption_locus(reader, binding, manifest, claim, timeline):
    if (binding["caption_evidence_available"] is not True or not binding["context"]["narrated"]
            or timeline["caption_status"] != "measured_utterance_windows"):
        raise ValueError("No measured narrated caption.")
    pins = binding["artifacts"]
    statement = " ".join(claim["statement"].split())
    if not statement:
        raise ValueError("Empty declared claim.")
    cue = _one(c for c in timeline["captions"] if " ".join(c["text"].split()) == statement)
    event = _one(claim["event_ids"])
    shot = _one(s["id"] for s in manifest["shots"] if event in s["event_ids"])
    planned = _one(p for p in manifest["timeline"]["video"] if p["shot_id"] == shot)
    placed = _one(p for p in timeline["video"] if p["asset_id"] == shot)
    if any(placed[k] != planned[k] for k in ("id", "start_frame", "duration_frames", "source_in_frame")):
        raise ValueError("Wrong compiled video locus.")
    audio = _one(p for p in timeline["audio"] if p["asset_id"] == cue["asset_id"] and p["kind"] == "narration")
    audio_plan = _one(p for p in manifest["timeline"]["audio"] if p["audio_id"] == cue["asset_id"])
    if (audio["source_in_sample"] != 0 or audio_plan["source_in_frame"] != 0
            or any(audio[k] != audio_plan[k] for k in ("id", "start_frame", "duration_frames"))):
        raise ValueError("Wrong compiled caption audio locus.")
    start_ms, end_ms = cue["start_ms"], cue["end_ms"]
    start = Fraction(audio["start_frame"] * 1000, 30)
    end = start + Fraction(audio["sample_count"] * 1000, audio["sample_rate"])
    if not start - 1 <= start_ms < end_ms <= end + 1:
        raise ValueError("Timed cue did not fit the measured audio window.")
    first, last = max(start_ms, start) * Fraction(30, 1000), min(end_ms, end) * Fraction(30, 1000)
    if first >= last:
        raise ValueError("No measured cue intersection.")
    lo = first.numerator // first.denominator
    hi = -(-last.numerator // last.denominator)
    if not all(0 <= p["start_frame"] <= lo < hi <= p["start_frame"] + p["duration_frames"]
               <= timeline["duration_frames"] for p in (placed, audio)):
        raise ValueError("Cue is not inside the claim's unique authored cut.")
    rev = placed["asset_revision_id"]
    digest = timeline["source_hashes"][shot]
    video = reader.assets.get(rev)
    if video.asset_id != shot or video.kind != "video" or video.sha256 != digest:
        raise ValueError("Wrong retained visual source.")
    verify_sealed_bytes(reader.assets, video)
    return CaptionLocus("retained_caption", CAPTION_METHOD, cue["id"], shot, placed["id"],
                        pins["_captions"]["revision_id"], pins["_captions"]["sha256"],
                        pins["_render"]["revision_id"], pins["_render"]["sha256"], rev, digest,
                        lo, hi, start_ms, end_ms)


def _private_flags(studio):
    return (studio.v3_offline_enabled is True and studio.v3_director_journal_enabled is True
            and studio.v3_review_ui_enabled is True and studio.accounts.public_signup is False
            and studio.live.deployment_enabled is False)


@dataclass(frozen=True, init=False)
class PrivateFactualDiagnostics:
    """Internal attachment; minted from configured Studio, not request data."""
    _studio: object
    _legacy: object

    def __init__(self, studio, token):
        if token is not _STARTUP:
            raise TypeError("A trusted private startup is required.")
        object.__setattr__(self, "_studio", studio)
        object.__setattr__(self, "_legacy", studio.store)

    @classmethod
    def from_startup(cls, studio):
        from ..server import Studio

        # Explicit literal opt-in and explicit nonlive server flags. Nothing
        # enables this capability from an HTTP request. No registration or DDL.
        if (type(studio) is not Studio or os.getenv("CUTLINE_V3_FACTUAL_DIAGNOSTICS") != "1"
                or os.getenv("CUTLINE_ENABLE_LIVE") != "0" or not _private_flags(studio)):
            return None
        return cls(studio, _STARTUP)


def read_factual_diagnostic(capability: PrivateFactualDiagnostics | None, reader: ReviewService,
                            director: DirectorExecution, run_id: str, session_id: str,
                            claim_id: str) -> FactualDiagnostic:
    """Describe saved custody only; a later seek must reauthorize independently."""
    if (type(capability) is not PrivateFactualDiagnostics or not _private_flags(capability._studio)
            or capability._studio.store is not capability._legacy
            or type(reader) is not ReviewService or type(director) is not DirectorExecution
            or director.store is not reader.store or reader.store.legacy is not capability._legacy
            or reader.store.scope != _OWNER or reader.scope != _OWNER
            or reader.store._fixture_plan_digest is not None or reader.store._private_compiler is not None
            or director.scope != _OWNER.to_dict()):
        return FactualDiagnostic("PRIVATE_REVIEW_UNAVAILABLE")
    try:
        with reader.store.tx(False, share_reads=True) as cx:
            session, binding = _review_record(reader, cx, run_id, session_id)
            try:
                lineage = director.lineage(run_id)
                origin, plan = lineage["origin"], lineage["binding"]
                review, execution = plan["review"], plan["execution"]
                if (lineage["scope"] != binding["scope"] or lineage["run_id"] != run_id
                        or lineage["current_binding"] is not True or lineage["factual_approval"] is not False
                        or lineage["lineage_kind"] != "direct_director_admission"
                        or origin["root_run_id"] != run_id or origin["edits"]
                        or plan["factual_intent"] != "nonfiction" or plan["source_reviewed"] is not False
                        or type(plan["provider_requests"]) is not int or plan["provider_requests"] != 0
                        or plan["provider_dispatch_authorized"] is not False
                        or review["source_support"] != "unverified" or review["response_source"] != "offline_import"
                        or execution["compiler_version"] != COMPILER_VERSION
                        or execution["revision_id"] != binding["execution_revision_id"]
                        or execution["digest"] != binding["execution_digest"]
                        or digest_json(review["manifest"]) != binding["manifest_sha256"]
                        or digest_json(review["claims"]) != plan["claims_sha256"]):
                    raise ValueError("Unsupported factual lineage.")
            except (ValueError, KeyError, TypeError, Conflict, JournalError, LineageError):
                return FactualDiagnostic("DIRECT_NONFICTION_LINEAGE_UNAVAILABLE")
            try:
                if not isinstance(claim_id, str) or _ID.fullmatch(claim_id) is None:
                    raise ValueError("Unknown claim ID.")
                claim = _one(c for c in review["claims"] if c["id"] == claim_id)
                claim_pin = digest_json({
                    "owner_scope": binding["scope"], "review_session": session["id"], "principal": reader.principal_id,
                    "review_binding": digest_json(binding), "journal_snapshot": plan["journal_snapshot_sha256"],
                    "declared_context_revision": plan["source_context_revision_id"],
                    "declared_context": plan["source_context_sha256"], "claim": claim,
                })
            except (ValueError, KeyError, TypeError):
                return FactualDiagnostic("DECLARED_CLAIM_UNAVAILABLE")
            try:
                revision = ExecutionRevision.from_dict(execution)
                timeline = _retained_snapshot(reader, cx, binding, revision)
                result = _caption_locus(reader, binding, review["manifest"], claim, timeline)
            except (Conflict, ValueError, KeyError, TypeError, OSError, RecursionError, MediaError):
                return FactualDiagnostic("CAPTION_LOCUS_UNAVAILABLE", claim_pin)
        # Reconfirm current persisted identity in a fresh scoped snapshot and
        # check the retained bytes again. This is evidence, never a future URL
        # grant or promise that files cannot change after this function returns.
        with reader.store.tx(False, share_reads=True) as cx:
            _, current = _review_record(reader, cx, run_id, session_id)
            if current != binding or director.lineage(run_id) != lineage:
                return FactualDiagnostic("PRIVATE_REVIEW_STALE")
            later = _retained_snapshot(reader, cx, current, revision)
            if _caption_locus(reader, current, review["manifest"], claim, later) != result:
                return FactualDiagnostic("PRIVATE_REVIEW_STALE")
        if not _private_flags(capability._studio) or capability._studio.store is not capability._legacy:
            return FactualDiagnostic("PRIVATE_REVIEW_UNAVAILABLE")
        return FactualDiagnostic("SOURCE_AND_OBSERVED_MEDIA_UNASSESSED", claim_pin, result)
    except ReviewError as err:
        return FactualDiagnostic("PRIVATE_REVIEW_STALE" if err.code in ("REVIEW_STALE", "REVIEW_SESSION_EXPIRED")
                                 else "PRIVATE_REVIEW_UNAVAILABLE")
    except (Conflict, JournalError, LineageError, MediaError, ValueError, TypeError, KeyError, OSError, RecursionError, sqlite3.Error):
        return FactualDiagnostic("PRIVATE_REVIEW_UNAVAILABLE")

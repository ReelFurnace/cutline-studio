"""Owner-only sealed review snapshot of one completed narrated dissolve."""
from fractions import Fraction
from hashlib import sha256
import json

from .execution import digest_json
from .measured_edit import _read_verified
from .private_claimed_export import SCHEMA as RECEIPT_SCHEMA, _load
from .private_gain_review_bundle import (GainReviewBundle, _EXECUTION, _MANIFEST_MAX, _MEDIA,
    _SCOPE, _SHA, _UUID, _match, _media_pin, _pin, _require, _wire, _write_review_packet)
from .private_gain_vault import existing_private_gain_assets
from .private_narrated_dissolve_execution import (_TECH, _VERIFIED, _producer, reopen_private_narrated_dissolve)
from .private_narrated_dissolve_revision import (NARRATED_DISSOLVE_COMPILER, PrivateNarratedDissolveRevision,
                                                _MAX_VTT, _valid_pin, require_complete_parent_rows)
from .store import V3Store


_SCHEMA = "cutline.private-narrated-dissolve-review-packet.v1"
_REPORT_LIMIT = 32_768
_TERMINAL_ONLY = {"schema_version", "stage", "verification", "render_attempt_id", "technical_scope",
                 "technical_verdict", "publication_authorized", "creative_verdict"}


def _report_wire(receipt):
    return _wire({key: value for key, value in receipt.items() if key not in _TERMINAL_ONLY})


def _narrated_manifest(raw, expected, run_id, verify_attempt):
    _require(type(raw) is bytes and 0 < len(raw) <= _MANIFEST_MAX and sha256(raw).hexdigest() == expected)
    data = json.loads(raw)
    _require(type(data) is dict and set(data) == {"schema_version", "scope", "execution_revision_id",
        "run_id", "caption_attempt_id", "render_attempt_id", "verify_attempt_id", "receipt_sha256",
        "verification", "receipt", "mp4", "vtt", "source_caption"}
        and _wire(data) == raw and data["schema_version"] == _SCHEMA and data["scope"] == _SCOPE
        and data["run_id"] == run_id and _match(run_id, _UUID)
        and data["verify_attempt_id"] == verify_attempt and _match(verify_attempt, _UUID)
        and _match(data["caption_attempt_id"], _UUID) and _match(data["render_attempt_id"], _UUID)
        and len({data["caption_attempt_id"], data["render_attempt_id"], verify_attempt}) == 3
        and _match(data["execution_revision_id"], _EXECUTION) and _match(data["receipt_sha256"], _SHA))
    receipt = data["receipt"]
    _require(type(receipt) is dict and _TERMINAL_ONLY <= set(receipt)
        and digest_json(receipt) == data["receipt_sha256"]
        and receipt["schema_version"] == RECEIPT_SCHEMA and receipt["stage"] == _VERIFIED
        and receipt["scope"] == _SCOPE and receipt["run_id"] == run_id
        and receipt["execution_revision_id"] == data["execution_revision_id"]
        and receipt["attempt_id"] == verify_attempt and receipt["render_attempt_id"] == data["render_attempt_id"]
        and receipt["caption"]["attempt_id"] == data["caption_attempt_id"] and receipt["node_id"] == "verify:dissolve"
        and _match(receipt["parents_sha256"], _SHA) and _match(receipt["render_receipt_sha256"], _SHA)
        and _match(receipt["request_sha256"], _SHA) and _match(receipt["caption"]["request_sha256"], _SHA)
        and receipt["technical_scope"] == _TECH and receipt["technical_verdict"] == "pass"
        and receipt["publication_authorized"] is False and receipt["creative_verdict"] == "not_assessed")
    report_wire = _report_wire(receipt)
    verification = _media_pin(data["verification"], _REPORT_LIMIT)
    media, sidecar = (_media_pin(data[key], limit) for key, limit in (("mp4", _MEDIA["mp4"][2]), ("vtt", _MAX_VTT)))
    for terminal_pin, packet_pin in ((receipt["verification"], verification), (receipt["media"], media),
                                     (receipt["caption"]["asset"], sidecar)):
        _require(terminal_pin == {"revision_id": packet_pin["asset_revision_id"],
                                  "sha256": packet_pin["sha256"], "size_bytes": packet_pin["size_bytes"]})
    source = data["source_caption"]
    _require(_valid_pin(source, _MAX_VTT) and (sidecar["sha256"], sidecar["size_bytes"]) ==
        (source["sha256"], source["size_bytes"]) and len({sidecar["asset_revision_id"],
        verification["asset_revision_id"], media["asset_revision_id"], source["revision_id"]}) == 4
        and (verification["sha256"], verification["size_bytes"]) == (sha256(report_wire).hexdigest(), len(report_wire)))
    measured = receipt["measurements"]
    cue = measured["crossing_cue_ms"]
    _require(type(measured["video_frames"]) is int and measured["video_frames"] == 450
        and type(measured["video_end_ticks"]) is int and measured["video_end_ticks"] == 450 * 512
        and type(measured["audio_program_samples"]) is int and measured["audio_program_samples"] == 720_000
        and type(measured["decoded_samples"]) is int and 720_000 <= measured["decoded_samples"] <= 721_024
        and _match(measured["decoded_pcm_sha256"], _SHA) and _match(measured["video_frame_sequence_sha256"], _SHA)
        and type(cue) is list and len(cue) == 2 and all(type(ms) is int for ms in cue)
        and 0 <= cue[0] < Fraction(22_000, 3) and Fraction(23_000, 3) < cue[1] <= 15_000)
    return data


class NarratedDissolveReviewBundle(GainReviewBundle):
    """Separate startup authority; never interpreted as a gain or active vault."""
    _profile = "narrated_dissolve"
    _root_env = "CUTLINE_V3_PRIVATE_NARRATED_DISSOLVE_REVIEW_PACKET"
    _digest_env = "CUTLINE_V3_PRIVATE_NARRATED_DISSOLVE_REVIEW_SHA256"
    _validate_manifest = staticmethod(_narrated_manifest)

    def _extra_status(self, data):
        return {"caption_attempt_id": data["caption_attempt_id"]}


def _pinned_narrated_dissolve(store, run_id, verify_attempt):
    _require(type(store) is V3Store and store._private_compiler == NARRATED_DISSOLVE_COMPILER
        and store.scope.to_dict() == _SCOPE and _match(run_id, _UUID) and _match(verify_attempt, _UUID))
    receipt = reopen_private_narrated_dissolve(store, run_id)
    _require(receipt["attempt_id"] == verify_attempt)
    assets = existing_private_gain_assets(store)
    with store.tx(False, share_reads=True) as cx:
        revision = store._read_revision(cx, run_id)
        _require(type(revision) is PrivateNarratedDissolveRevision
                 and revision.revision_id == receipt["execution_revision_id"])
        require_complete_parent_rows(store, cx, revision, assets=assets)
        state = cx.execute("SELECT state,cancel_requested FROM v3_runs WHERE id=?", (run_id,)).fetchone()
        _require(state is not None and tuple(state) == ("review", 0))
        caption, render, verify = (_producer(cx, run_id, node.node_id) for node in revision.nodes)
        _require(_load(cx, verify["id"]) == receipt
            and (caption["id"], render["id"], verify["id"]) ==
                (receipt["caption"]["attempt_id"], receipt["render_attempt_id"], verify_attempt)
            and (caption["request_digest"], verify["request_digest"]) ==
                (receipt["caption"]["request_sha256"], receipt["request_sha256"])
            and receipt["parents_sha256"] == digest_json(revision.manifest["parents"]))
        vtt = assets.get(caption["asset_revision_id"])
        video = assets.get(render["asset_revision_id"])
        report = assets.get(verify["asset_revision_id"])
        _require(vtt.kind == "captions" and video.kind == "video" and report.kind == "json"
            and all(asset.provenance == "synthetic_offline" for asset in (vtt, video, report)))
        # Rehash the actual retained report on this same terminal snapshot,
        # not only the inferred report bytes inside the earlier reopen.
        _require(_read_verified(assets, report, limit=_REPORT_LIMIT) == _report_wire(receipt))
        packet = {"schema_version": _SCHEMA, "scope": _SCOPE, "run_id": run_id,
            "execution_revision_id": revision.revision_id, "caption_attempt_id": caption["id"],
            "render_attempt_id": render["id"], "verify_attempt_id": verify_attempt,
            "receipt_sha256": digest_json(receipt), "receipt": receipt,
            "verification": _pin(report), "mp4": _pin(video), "vtt": _pin(vtt),
            "source_caption": revision.manifest["caption"]}
        raw = _wire(packet)
        _narrated_manifest(raw, sha256(raw).hexdigest(), run_id, verify_attempt)
        return raw, assets, (video, vtt)


def write_private_narrated_dissolve_review_packet(store, run_id, verify_attempt, destination):
    """Trusted local authoring only; same atomic selected snapshot protocol."""
    return _write_review_packet(store, run_id, verify_attempt, destination, _pinned_narrated_dissolve)

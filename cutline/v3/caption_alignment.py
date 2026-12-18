"""Measured #81 utterance windows; no ASR, provider or word timing inference."""
from array import array
from fractions import Fraction
import hashlib
import html
import sys
import textwrap
import wave

from .caption_hold import PinnedSpeechWindowMismatch, SpeechWindowEvidence
from .execution import digest_json
from .media_probe import DEFAULT_LIMITS, MediaError, canonical, probe_audio
from .speech import CAPTION_COMPILER_VERSION, CAPTION_METHOD, matches_raw_speech
from .timeline import CompiledTimeline, compile_timeline, validate_timeline

METHOD = CAPTION_METHOD
REPORT_SCHEMA = "cutline.pinned-caption-evidence.v1"
_WINDOW_FIELDS = {"utterance_id", "pause_before_samples", "start_sample", "end_sample",
                  "native_sample_count", "take_sha256"}
_MIN_DWELL_MS = 500
_MAX_CPS = 22
_MIN_ACTIVITY_SAMPLE = 64
_MAX_QUIET_TAIL = Fraction(1, 2)
_INCONCLUSIVE_REASONS = {"SOURCE_BINDING_UNVERIFIED", "WINDOW_LAYOUT_UNVERIFIED", "JOIN_NOT_SILENT",
                         "ACTIVITY_UNVERIFIED", "CAPTION_READABILITY_UNVERIFIED"}


def _confidence(status):
    return "verified_fixture_window" if status == "measured_utterance_windows" else status


def _coverage(data):
    status = data["caption_status"]
    if status == "measured_utterance_windows":
        return "complete"
    if status == "inconclusive" and data["captions"]:
        return "partial_preview"
    return status


def caption_delivery(data, evidence, sidecar_bytes):
    """Disclose whether these exact caption bytes cover the whole speech track."""
    coverage = _coverage(data)
    return {"schema_version": "cutline.pinned-caption-delivery.v1", "coverage": coverage,
            "complete": coverage == "complete", "cue_count": len(data["captions"]),
            "caption_sha256": hashlib.sha256(sidecar_bytes).hexdigest(),
            "caption_report_sha256": evidence["report_sha256"], "timeline_sha256": evidence["timeline_sha256"]}


def _digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def _plans(revision):
    from .private_claimed_revision import PrivateClaimedRevision
    from .private_narrated_revision import PrivateNarratedRevision

    if (revision.compiler_version != CAPTION_COMPILER_VERSION
            and type(revision) not in (PrivateClaimedRevision, PrivateNarratedRevision)):
        raise MediaError("CAPTION_POLICY", "Pinned caption evidence requires a pinned offline speech revision.")
    return {node.asset_id: node.request["speech"] for node in revision.nodes if node.kind == "audio"}


def _read_signal(source, length, start, *, silence=False, cancelled):
    """Scan bounded raw mono PCM; sample activity is not lexical alignment."""
    first, last = None, None
    for offset in range(0, length, 8192):
        if cancelled():
            raise MediaError("MEDIA_CANCELLED", "The local caption measurement was cancelled.")
        count = min(8192, length - offset)
        block = source.readframes(count)
        if len(block) != count * 2:
            raise MediaError("CAPTION_PCM_CHANGED", "The native audio no longer matches its decoded bounds.")
        if silence:
            if any(block):
                return False
            continue
        pcm = array("h", block)
        if sys.byteorder != "little":
            pcm.byteswap()
        for index, value in enumerate(pcm):
            if abs(value) >= _MIN_ACTIVITY_SAMPLE:
                absolute = start + offset + index
                first = absolute if first is None else first
                last = absolute + 1
    return True if silence else (first, last)


def _window_layout(saved, planned, count):
    if type(saved) is not list or len(saved) != len(planned) or not saved:
        return False
    cursor = 0
    for item, plan in zip(saved, planned, strict=True):
        if type(item) is not dict or set(item) != _WINDOW_FIELDS or item["utterance_id"] != plan["utterance_id"]:
            return False
        start, end, pause, length = (item[key] for key in ("start_sample", "end_sample",
            "pause_before_samples", "native_sample_count"))
        if any(type(number) is not int for number in (start, end, pause, length)):
            return False
        checksum = item["take_sha256"]
        if (pause != plan["pause_before_samples"] or start != cursor + pause
                or not 0 <= start < end <= count or length != end - start
                or not isinstance(checksum, str) or len(checksum) != 64
                or any(char not in "0123456789abcdef" for char in checksum)):
            return False
        cursor = end
    return cursor == count


def _cue(entry, plan, start, end, index):
    # Round inward: neither endpoint can cross the exact half-open audio
    # window. This also avoids a 1 ms overlap at fractional frame boundaries.
    origin = Fraction(entry["start_frame"], 30)
    a = (origin + Fraction(start, entry["sample_rate"])) * 1000
    b = (origin + Fraction(end, entry["sample_rate"])) * 1000
    start_ms, end_ms = -(-a.numerator // a.denominator), b.numerator // b.denominator
    text = " ".join(plan["text"].split())
    lines = textwrap.wrap(text, width=42, break_long_words=False, break_on_hyphens=False)
    if (not 1 <= len(lines) <= 2 or any(len(line) > 42 for line in lines)
            or end_ms - start_ms < _MIN_DWELL_MS or len(text) * 1000 > _MAX_CPS * (end_ms - start_ms)):
        return None
    return {"id": f"{entry['id']}_cue_{index}", "asset_id": entry["asset_id"],
            "start_ms": start_ms, "end_ms": end_ms, "text": "\n".join(lines), "precision": "utterance_window"}


def _segment(entry, asset, plan, asset_store, *, cancelled):
    logical = entry["asset_id"]
    proof = {"asset_id": logical, "asset_revision_id": asset.revision_id, "content_sha256": asset.sha256,
             "request_sha256": plan["request_sha256"], "transcript_sha256": plan["transcript_sha256"],
             "sample_rate": entry["sample_rate"], "sample_count": entry["sample_count"],
             "output_start_frame": entry["start_frame"], "output_window_frames": entry["duration_frames"],
             "status": "inconclusive", "reason": "SOURCE_BINDING_UNVERIFIED", "windows": []}
    if not matches_raw_speech(asset, plan):
        return [], proof
    takes = asset.metadata["speech"].get("utterances")
    planned = plan["utterances"]
    if not _window_layout(takes, planned, entry["sample_count"]):
        return [], {**proof, "reason": "WINDOW_LAYOUT_UNVERIFIED"}
    cues, cursor, reasons = [], 0, set()
    with wave.open(str(asset_store.path(asset, verify=True)), "rb") as pcm:
        for index, (take, request) in enumerate(zip(takes, planned, strict=True)):
            start, end = take["start_sample"], take["end_sample"]
            if not _read_signal(pcm, start - cursor, cursor, silence=True, cancelled=cancelled):
                return [], {**proof, "reason": "JOIN_NOT_SILENT"}
            first, last = _read_signal(pcm, end - start, start, cancelled=cancelled)
            cursor = end
            if first is None:
                reasons.add("ACTIVITY_UNVERIFIED")
            elif Fraction(end - last, entry["sample_rate"]) > _MAX_QUIET_TAIL:
                raise MediaError("SPEECH_UNEXPLAINED_TAIL", "A pinned utterance ends with more than 500 ms of unexplained quiet.",
                    "Review the original recording; do not trim words or buy another take automatically.")
            cue = _cue(entry, request, start, end, index)
            if cue is None:
                reasons.add("CAPTION_READABILITY_UNVERIFIED")
            else:
                cues.append(cue)
            proof["windows"].append({"utterance_id": request["utterance_id"], "start_sample": start,
                "end_sample": end, "first_active_sample": first, "active_end_sample": last,
                "start_ms": cue["start_ms"] if cue else None, "end_ms": cue["end_ms"] if cue else None})
    if reasons:
        return [], {**proof, "reason": sorted(reasons)[0]}
    return cues, {**proof, "status": "measured_utterance_windows", "reason": None}


def _explain_window_hold(revision, plans, assets, asset_store, limits):
    for entry in revision.manifest["timeline"]["audio"]:
        asset = assets.get(entry["audio_id"])
        if asset is None or asset.kind != "audio":
            continue
        measured = probe_audio(asset_store.path(asset, verify=True), limits=limits)
        remaining = Fraction(entry["duration_frames"], 30) - Fraction(measured["sample_count"], measured["sample_rate"])
        if not 0 <= remaining <= Fraction(1, 30):
            shorter = remaining < 0
            amount_ms = round(float(abs(remaining) * 1000), 3)
            code = "SPEECH_WINDOW_SHORT" if shorter else "SPEECH_WINDOW_EXTRA_SILENCE"
            message = (f"The window {'cuts off' if shorter else 'adds'} {amount_ms:g} ms of "
                       f"{'measured narration' if shorter else 'unexplained silence'}.")
            action = "Revise the edit using the exact original samples; no speech retiming or retry was applied."
            plan = plans.get(entry["audio_id"])
            if plan is not None and matches_raw_speech(asset, plan):
                witness = SpeechWindowEvidence(entry["id"], entry["audio_id"], asset.revision_id, asset.sha256,
                    plan["request_sha256"], entry["duration_frames"], measured["sample_count"], measured["sample_rate"])
                if witness.code() == code:
                    raise PinnedSpeechWindowMismatch(witness, code, message, action)
            raise MediaError(code, message, action)


def compile_pinned_caption_timeline(revision, *, assets, asset_store, runner=None, limits=DEFAULT_LIMITS):
    plans = _plans(revision)
    try:
        base = compile_timeline(revision.manifest, assets=assets, asset_store=asset_store, runner=runner, limits=limits)
    except MediaError as error:
        if error.code == "SPEECH_TIMING_HOLD":
            _explain_window_hold(revision, plans, assets, asset_store, limits)
        raise
    data = base.to_dict()
    cancelled = runner.cancelled if runner else lambda: False
    evidence, cues = [], []
    for entry in data["audio"]:
        if entry["kind"] == "narration":
            logical = entry["asset_id"]
            source_cues, report = _segment(entry, assets[logical], plans[logical], asset_store, cancelled=cancelled)
            evidence.append(report)
            cues.extend(source_cues)
    status = ("not_applicable" if not evidence else "inconclusive"
              if any(segment["status"] == "inconclusive" for segment in evidence) else "measured_utterance_windows")
    # Keep only fully verified source-segment cues; a later unverified
    # segment makes the whole track inconclusive but not the clean MP4.
    data["captions"], data["caption_status"] = cues, status
    validate_timeline(data)
    encoded = canonical(data)
    timeline = CompiledTimeline(encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest())
    report = {"schema_version": REPORT_SCHEMA, "method": METHOD, "timeline_sha256": timeline.digest,
        "execution_digest": revision.digest, "status": status, "confidence": _confidence(status), "coverage": _coverage(data),
        "precision": "utterance_window",
        "word_alignment": False, "auditory_transcript": "not_assessed", "source_timebase": "native_samples",
        "output_timebase": "30fps_and_inward_ms", "segments": evidence}
    return timeline, {**report, "report_sha256": _digest(report)}


def verify_pinned_caption_report(data, report, revision):
    """Check the saved immutable proof without changing captions or audio."""
    plans = _plans(revision)
    try:
        expected = {"schema_version": REPORT_SCHEMA, "method": METHOD, "timeline_sha256": _digest(data),
            "execution_digest": revision.digest, "status": data["caption_status"], "confidence": _confidence(data["caption_status"]),
            "coverage": _coverage(data),
            "precision": "utterance_window",
            "word_alignment": False, "auditory_transcript": "not_assessed", "source_timebase": "native_samples",
            "output_timebase": "30fps_and_inward_ms"}
        if (type(report) is not dict or set(report) != set(expected) | {"segments", "report_sha256"}
                or any(report[key] != value for key, value in expected.items()) or report["word_alignment"] is not False
                or report["report_sha256"] != _digest({k: v for k, v in report.items() if k != "report_sha256"})):
            raise ValueError()
        entries = [entry for entry in data["audio"] if entry["kind"] == "narration"]
        if type(report["segments"]) is not list or len(report["segments"]) != len(entries):
            raise ValueError()
        expected_cues, inconclusive = [], False
        for entry, segment in zip(entries, report["segments"], strict=True):
            logical = entry["asset_id"]
            plan = plans[logical]
            if (segment["asset_id"] != logical or segment["asset_revision_id"] != entry["asset_revision_id"]
                    or segment["content_sha256"] != data["source_hashes"][logical]
                    or segment["request_sha256"] != plan["request_sha256"]
                    or segment["transcript_sha256"] != plan["transcript_sha256"]
                    or segment["sample_rate"] != entry["sample_rate"] or segment["sample_count"] != entry["sample_count"]
                    or segment["output_start_frame"] != entry["start_frame"]
                    or segment["output_window_frames"] != entry["duration_frames"]):
                raise ValueError()
            if segment["status"] == "inconclusive":
                if segment["reason"] not in _INCONCLUSIVE_REASONS:
                    raise ValueError()
                inconclusive = True
                continue
            if (segment["status"] != "measured_utterance_windows" or segment["reason"] is not None
                    or type(segment["windows"]) is not list or len(segment["windows"]) != len(plan["utterances"])):
                raise ValueError()
            previous = 0
            for index, (window, utterance) in enumerate(zip(segment["windows"], plan["utterances"], strict=True)):
                start, end = window["start_sample"], window["end_sample"]
                first, last = window["first_active_sample"], window["active_end_sample"]
                if (any(type(value) is not int for value in (start, end, first, last))
                        or start != previous + utterance["pause_before_samples"]
                        or not 0 <= start <= first < last <= end <= entry["sample_count"]
                        or Fraction(end - last, entry["sample_rate"]) > _MAX_QUIET_TAIL
                        or window["utterance_id"] != utterance["utterance_id"]):
                    raise ValueError()
                cue = _cue(entry, utterance, start, end, index)
                if cue is None or (window["start_ms"], window["end_ms"]) != (cue["start_ms"], cue["end_ms"]):
                    raise ValueError()
                expected_cues.append(cue)
                previous = end
            if previous != entry["sample_count"]:
                raise ValueError()
        status = ("not_applicable" if not entries else "inconclusive" if inconclusive else "measured_utterance_windows")
        if data["caption_status"] != status or expected_cues != data["captions"]:
            raise ValueError()
    except (KeyError, TypeError, ValueError, RecursionError):
        raise MediaError("CAPTION_EVIDENCE_CHANGED", "The saved measured captions do not match their pinned source evidence.") from None
    return report


def pinned_webvtt(timeline):
    validate_timeline(timeline)

    def stamp(value):
        return f"{value // 3600000:02}:{value // 60000 % 60:02}:{value // 1000 % 60:02}.{value % 1000:03}"

    coverage = _coverage(timeline)
    notice = ("Partial preview; this does not cover the whole narration." if coverage == "partial_preview" else
              "Intentionally silent; captions do not apply." if coverage == "not_applicable" else
              "Caption timing is inconclusive." if coverage == "inconclusive" else "Complete fixture utterance-window track.")
    lines = ["WEBVTT", "", f"NOTE {notice} No word alignment.", ""]
    for cue in timeline["captions"]:
        lines.extend([cue["id"], f"{stamp(cue['start_ms'])} --> {stamp(cue['end_ms'])} line:76% position:50% size:80% align:center",
                      html.escape(cue["text"], quote=False), ""])
    return "\n".join(lines) + "\n"

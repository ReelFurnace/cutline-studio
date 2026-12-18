"""Opt-in read-only audio measurements for a completed synthetic offline run."""
from array import array
from dataclasses import fields, replace
from decimal import Decimal
import json
import math
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import wave

from ..db import Conflict
from .assets import AssetRevision, AssetStore
from .audio import SAMPLE_RATE, SAMPLES_PER_FRAME
from .caption_alignment import verify_pinned_caption_report
from .caption_audio_evidence import verify_saved_audio_timing
from .execution import canonical, digest_json
from .measured_edit import _read_verified
from .media_probe import DEFAULT_LIMITS, MediaError, MediaLimits, ToolRunner, disk_preflight
from .render import RENDER_VERSION, validate_export
from .speech_execution import CAPTION_COMPILER_VERSION
from .timeline import validate_timeline


SCHEMA = "cutline.offline-mix-evidence.v1"
TRUE_PEAK_SCHEMA = "cutline.offline-mix-evidence.v2"
_LOUDNESS_FRAME = SAMPLE_RATE // 10
_MAX_LOUDNESS_BYTES = 65_536
_MAX_TRUE_PEAK_BYTES = 393_216
_METER_BLOCK = re.compile(rb"frame:\s*(\d{1,4})\s+pts:\s*(\d{1,9})\s+pts_time:\s*[0-9.e+-]+\s*")
_TRUE_PEAK = re.compile(rb"lavfi\.r128\.true_peaks_ch([01])=([0-9]{1,2})\.([0-9]{3})")
_LOUDNESS = re.compile(rb"lavfi\.r128\.I=(-?[0-9]{1,3}\.[0-9]{1,6})")
_EDGE_SAMPLES = 1_440
_QUIET_CEILING = 256  # Exclusive; not a psychoacoustic silence verdict.
_MAX_DOCUMENT = 262_144
_MAX_FRAMES = 1_800
_AAC_TAIL_MAX = 1_024
_ARTIFACTS = {"_timeline": "json", "_render": "video", "_verification": "json"}


def _require(valid, code, message):
    if not valid:
        raise MediaError(code, message)


def _bounded_limits(limits):
    if type(limits) is not MediaLimits:
        raise MediaError("MIX_EVIDENCE_LIMITS", "Offline audio measurement requires valid, bounded media limits.")
    for field in fields(MediaLimits):
        name = field.name
        value, default = getattr(limits, name), getattr(DEFAULT_LIMITS, name)
        valid = type(value) is int and (
            value >= default if name == "min_free_bytes" else
            0 < value <= default if name.startswith("max_") or name == "threads" else
            value == default
        )
        _require(valid, "MIX_EVIDENCE_LIMITS", "Offline audio measurement limits may not widen default bounds.")
    return limits


def _pcm_peak(stream, count, cancelled):
    peaks = [0, 0]
    left = count
    while left:
        if cancelled():
            raise MediaError("MEDIA_CANCELLED", "Offline audio measurement was cancelled.")
        frames = min(left, 4096)
        chunk = stream.readframes(frames)
        if len(chunk) != frames * 4:
            raise MediaError("MIX_EVIDENCE_PCM", "The decoded stereo PCM is incomplete.")
        samples = array("h")
        samples.frombytes(chunk)
        if sys.byteorder != "little":
            samples.byteswap()
        for channel in range(2):
            peaks[channel] = max(peaks[channel], max(map(abs, samples[channel::2]), default=0))
        left -= frames
    return peaks


def _positioned_peak(stream, start, end, cancel):
    stream.setpos(start)
    return _pcm_peak(stream, end - start, cancel)


def _measure_windows(path, meta, timeline, cancelled):
    program = timeline["duration_frames"] * SAMPLES_PER_FRAME
    rows, peaks = [], [0, 0]
    try:
        with wave.open(str(path), "rb") as stream:
            _require((stream.getframerate(), stream.getnchannels(), stream.getsampwidth(), stream.getnframes())
                     == (SAMPLE_RATE, 2, 2, meta["sample_count"]) and program <= stream.getnframes() <= program + _AAC_TAIL_MAX,
                     "MIX_EVIDENCE_PCM", "The decoded audio does not match the program sample clock.")
            for entry in timeline["audio"]:
                start = entry["start_frame"] * SAMPLES_PER_FRAME
                end = start + entry["duration_frames"] * SAMPLES_PER_FRAME
                values = _positioned_peak(stream, start, end, cancelled)
                peaks = [max(a, b) for a, b in zip(peaks, values, strict=True)]
                row = {"placement_id": entry["id"], "kind": entry["kind"],
                       "samples_per_channel": [start, end], "sample_peaks_s16": values,
                       "source_revision_id": entry["asset_revision_id"]}
                if entry["kind"] == "narration":
                    _require(max(values) > 1, "MIX_NARRATION_WINDOW_EMPTY",
                             "A planned narration interval contains no observed speech signal.")
                    row["status"] = "signal_present_not_transcribed"
                elif timeline["audio_policy"] == "fully_silent":
                    _require(max(values) <= 1, "MIX_UNEXPECTED_SOUND",
                             "The fully silent soundtrack contains decoded signal.")
                    row.update(status="quiet_within_full_silence_tolerance",
                               checked_samples_per_channel=[start, end], checked_peak_s16=values)
                elif end - start <= 2 * _EDGE_SAMPLES:
                    row.update(status="not_assessed_short_interior",
                               checked_samples_per_channel=None, checked_peak_s16=None)
                else:
                    low, high = start + _EDGE_SAMPLES, end - _EDGE_SAMPLES
                    interior = _positioned_peak(stream, low, high, cancelled)
                    _require(max(interior) < _QUIET_CEILING, "MIX_UNEXPECTED_SOUND",
                             "Decoded audio contains unexpected signal inside declared silence.")
                    row.update(status="quiet_within_interior_tolerance",
                               checked_samples_per_channel=[low, high], checked_peak_s16=interior)
                rows.append(row)
    except MediaError:
        raise
    except (OSError, ValueError, wave.Error, EOFError):
        raise MediaError("MIX_EVIDENCE_PCM", "The decoded stereo PCM could not be measured.") from None
    return {"program_samples_per_channel": program, "aac_tail_samples_per_channel": meta["sample_count"] - program,
            "sample_rate": SAMPLE_RATE, "channels": 2, "sample_peaks_s16": peaks,
            "sample_peak_mdbfs": [round(20_000 * math.log10(value / 32768)) if value else None for value in peaks],
            "true_peak_measured": False, "placements": rows}


def _measure_loudness(path, mix, runner, limits):
    frames = mix["program_samples_per_channel"]
    if max(mix["sample_peaks_s16"]) <= 1:
        return {"status": "not_assessed_digital_silence", "integrated_milli_lufs": None}
    if frames < 4 * _LOUDNESS_FRAME:
        return {"status": "not_assessed_short_program", "integrated_milli_lufs": None}
    if limits.max_temporary_bytes < path.stat().st_size + _MAX_LOUDNESS_BYTES:
        raise MediaError("TEMPORARY_LIMIT", "Offline loudness measurement exceeds its scratch budget.")
    filters = (f"atrim=end_sample={frames},asetpts=PTS-STARTPTS,ebur128=metadata=1:framelog=verbose,"
               "ametadata=mode=print:key=lavfi.r128.I:file=mix-r128.txt")
    runner.run("ffmpeg", ["-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
        "-xerror", "-protocol_whitelist", "file", "-f", "wav", "-i", str(path), "-map", "0:a:0",
        "-af", filters, "-f", "null", "-"], cwd=path.parent, timeout=30, file_limit=_MAX_LOUDNESS_BYTES)
    file = path.parent / "mix-r128.txt"
    with file.open("rb") as source:
        raw = source.read(_MAX_LOUDNESS_BYTES + 1)
    values = [m.group(1) for line in raw.splitlines() if (m := _LOUDNESS.fullmatch(line))]
    count = frames // _LOUDNESS_FRAME
    _require(len(raw) <= _MAX_LOUDNESS_BYTES and count <= len(values) <= count + 1,
             "MIX_LOUDNESS_METADATA", "The local meter did not report coverage for the decoded program.")
    integrated = Decimal(values[-1].decode("ascii"))
    _require(-70 <= integrated <= 10, "MIX_LOUDNESS_METADATA",
             "The local meter returned an invalid integrated loudness reading.")
    if integrated == -70:
        return {"status": "not_assessed_below_meter_gate", "integrated_milli_lufs": None}
    return {"status": "measured", "integrated_milli_lufs": int(round(integrated * 1000))}


def _parse_true_peak(raw, expected_blocks, program_samples):
    code = "MIX_TRUE_PEAK_METADATA"
    message = "The local true-peak meter did not cover the exact decoded program."
    _require(0 < len(raw) <= _MAX_TRUE_PEAK_BYTES, code, message)
    blocks = []
    for line in raw.splitlines():
        if match := _METER_BLOCK.fullmatch(line):
            index, pts = map(int, match.groups())
            _require(index == len(blocks) < expected_blocks and pts == index * _LOUDNESS_FRAME,
                     code, message)
            blocks.append({})
        elif match := _TRUE_PEAK.fullmatch(line):
            channel = int(match[1])
            _require(blocks and channel not in blocks[-1], code, message)
            blocks[-1][channel] = int(match[2]) * 1000 + int(match[3])
        elif line.startswith((b"frame:", b"lavfi.r128.true_peaks_ch")):
            raise MediaError(code, message)
    _require(len(blocks) == expected_blocks and all(set(b) == {0, 1} for b in blocks), code, message)
    _require(all(right[ch] >= left[ch] for left, right in zip(blocks, blocks[1:]) for ch in (0, 1)),
             code, message)
    milli = [blocks[-1][ch] for ch in (0, 1)]
    maximum = max(milli)
    return {
        "method": "ffmpeg-ebur128-native-audio-true-peak-v1",
        "program_samples_per_channel": program_samples,
        "meter_flush_samples_per_channel": expected_blocks * _LOUDNESS_FRAME - program_samples,
        "per_channel_linear_milli_full_scale": milli,
        "per_channel_milli_dbtp": [round(20_000 * math.log10(value / 1000)) if value else None for value in milli],
        "full_scale_status": ("above_full_scale" if maximum > 1000 else
                              "at_full_scale_to_meter_precision" if maximum == 1000 else
                              "below_full_scale" if maximum else "below_meter_resolution"),
    }


def _measure_native_true_peak(snapshot, program_samples, runner):
    # Measure the native decoded stream, not the clipped/quantized s16 analysis WAV.
    # Extra silence exists only inside this meter, ensures the final partial
    # 100ms block and delayed oversampling samples are assessed, and never enters
    # the MP4, duration evidence, placement checks, or original loudness report.
    _require(type(program_samples) is int and 0 < program_samples <= _MAX_FRAMES * SAMPLES_PER_FRAME,
             "MIX_TRUE_PEAK_METADATA", "The local true-peak meter requires a bounded program sample clock.")
    blocks = (program_samples + _LOUDNESS_FRAME - 1) // _LOUDNESS_FRAME + 1
    padding = blocks * _LOUDNESS_FRAME - program_samples
    filters = (f"atrim=end_sample={program_samples},apad=pad_len={padding},"
               f"asettb=expr=1/{SAMPLE_RATE},asetpts=N,ebur128=metadata=1:peak=true:framelog=verbose,"
               "ametadata=mode=print:file=mix-true-peak.txt")
    runner.run("ffmpeg", ["-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
               "-xerror", "-err_detect", "explode", "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0",
               "-use_absolute_path", "0", "-i", str(snapshot), "-map", "0:a:0",
               "-af", filters, "-f", "null", "-"], cwd=snapshot.parent, timeout=30,
               file_limit=_MAX_TRUE_PEAK_BYTES)
    with (snapshot.parent / "mix-true-peak.txt").open("rb") as source:
        return _parse_true_peak(source.read(_MAX_TRUE_PEAK_BYTES + 1), blocks, program_samples)


def _document(asset_store, asset):
    raw = _read_verified(asset_store, asset, limit=_MAX_DOCUMENT)
    return json.loads(raw)


def _completed_mix_snapshot(store, run_id):
    # Materialize only identity and concrete input bindings in this read snapshot.
    # The decoder and file reads run outside the database transaction.
    with store.tx(False) as cx:
        run = cx.execute("SELECT id,revision_id,state,cancel_requested FROM v3_runs WHERE id=?",
                         (run_id,)).fetchone()
        _require(run is not None and run["state"] == "review" and not run["cancel_requested"],
                 "MIX_EVIDENCE_RUN", "Select a completed offline run in review.")
        revision = store._read_revision(cx, run_id)
        rows = store._verified_graph_rows(cx, run_id)
        specs = {n.node_id: n for n in revision.nodes}
        _require(all(row["state"] == "done" and row["asset_revision_id"] for row in rows),
                 "MIX_EVIDENCE_PIN", "The completed run does not have its full asset map.")
        complete = {specs[r["node_id"]].asset_id: r["asset_revision_id"] for r in rows}
        artifacts, producer_requests = {}, {}
        for row in rows:
            spec = specs[row["node_id"]]
            name = spec.asset_id
            if name not in _ARTIFACTS:
                continue
            saved = cx.execute(
                "SELECT a.asset_id,a.revision_id,a.kind,a.sha256,a.size_bytes,a.relative_path,a.metadata_json,"
                "a.provenance,a.producer_node_id,t.run_id,t.node_id,t.revision_id AS execution_revision_id,"
                "t.request_digest,t.request_json,t.transport FROM v3_assets a "
                "JOIN v3_attempts t ON t.id=a.producer_attempt_id WHERE a.revision_id=?",
                (row["asset_revision_id"],)).fetchone()
            request = store._materialize(cx, run, row, rows)
            request_sha = digest_json(request)
            bound = (run_id, spec.node_id, revision.revision_id, request_sha, canonical(request), "local")
            _require(saved is not None and
                     tuple(saved[k] for k in ("run_id", "node_id", "execution_revision_id",
                                               "request_digest", "request_json", "transport")) == bound
                     and saved["asset_id"] == name and
                     saved["producer_node_id"] == spec.node_id and saved["kind"] == _ARTIFACTS[name]
                     and saved["provenance"] == "synthetic_offline",
                     "MIX_EVIDENCE_PIN", "The retained artifact lacks its exact offline producer.")
            completed = cx.execute(
                "SELECT 1 FROM v3_attempts WHERE run_id=? AND node_id=? AND revision_id=? AND request_digest=? "
                "AND request_json=? AND transport=? AND state='completed' AND asset_revision_id=?",
                (*bound, row["asset_revision_id"])).fetchone()
            _require(completed is not None, "MIX_EVIDENCE_PIN", "The retained artifact has no matching completion.")
            artifacts[name] = AssetRevision(**{field.name: saved[field.name] for field in fields(AssetRevision)})
            producer_requests[name] = request_sha
        _require(_ARTIFACTS.keys() == artifacts.keys(), "MIX_EVIDENCE_PIN",
                 "The completed run does not contain its expected artifacts.")
        return revision, complete, artifacts, producer_requests


def inspect_scoped_offline_mix(run_id, *, asset_store, limits=DEFAULT_LIMITS, include_true_peak=False):
    """Inspect exact retained output bytes without changing any execution or asset.

    This is a trusted fixture entry point, not a public route or certification.
    Duration, streams, speech evidence, and renderer pins remain historical.
    Opt-in v2 adds native decoded true peak; default v1 remains unchanged.
    Neither loudness nor true peak is a creative grade or a publication decision.
    """
    _require(type(include_true_peak) is bool, "MIX_EVIDENCE_OPTION", "Select a valid true-peak measurement option.")
    limits = _bounded_limits(limits)
    _require(type(asset_store) is AssetStore, "MIX_EVIDENCE_SCOPE", "Existing authorized offline scope is required.")
    store = asset_store.store
    try:
        revision, complete, artifacts, producer_requests = _completed_mix_snapshot(store, run_id)
        render = artifacts["_render"]
        timeline = validate_timeline(_document(asset_store, artifacts["_timeline"]))
        old = _document(asset_store, artifacts["_verification"])
        timeline_digest = digest_json(timeline)
        _require(timeline["duration_frames"] <= _MAX_FRAMES
                 and render.metadata["timeline_digest"] == timeline_digest
                 and artifacts["_timeline"].metadata["timeline_digest"] == timeline_digest
                 and old["timeline_digest"] == timeline_digest
                 and old["artifact_sha256"] == render.sha256
                 and old["source_revisions"] == timeline["source_revisions"]
                 and old["source_hashes"] == timeline["source_hashes"]
                 and old["schema_version"] == "cutline.media-verification.v1"
                 and old["render_version"] == RENDER_VERSION
                 and old["technical_status"] == "pass" and old["native_audio_policy"] == "mute_all",
                 "MIX_EVIDENCE_PIN", "The render or verification does not match the retained timeline.")
        sources = {}
        for name, source in timeline["source_revisions"].items():
            a = asset_store.get(complete[name])
            _require(a.revision_id == source and a.sha256 == timeline["source_hashes"][name]
                     and a.provenance == "synthetic_offline", "MIX_EVIDENCE_PIN",
                     "An offline source does not match its original verified revision.")
            asset_store.path(a, verify=True)
            sources[name] = {"revision_id": a.revision_id, "sha256": a.sha256}
        speech_timing = "not_assessed"
        if revision.compiler_version == CAPTION_COMPILER_VERSION:
            evidence = verify_pinned_caption_report(timeline, artifacts["_timeline"].metadata["pinned_caption_evidence"], revision)
            _require(evidence["report_sha256"] == old["pinned_caption_evidence_sha256"],
                     "MIX_EVIDENCE_PIN", "The pinned narration witness differs from its caption evidence.")
            verify_saved_audio_timing(old, timeline)
            speech_timing = old["pinned_audio_timing"]["status"]

        root = asset_store.private_directory("work")
        decode_reserve = (timeline["duration_frames"] * SAMPLES_PER_FRAME + _AAC_TAIL_MAX) * 4 + 16_384
        scratch = render.size_bytes + decode_reserve + _MAX_LOUDNESS_BYTES
        if include_true_peak:
            scratch += _MAX_TRUE_PEAK_BYTES
        _require(0 < render.size_bytes <= limits.max_input_bytes
                 and scratch <= limits.max_temporary_bytes, "TEMPORARY_LIMIT",
                 "Offline audio measurement exceeds its bounded source or scratch envelope.")
        disk_preflight(root, required_bytes=scratch, limits=limits)
        measurement_limits = replace(limits, max_temporary_bytes=limits.max_temporary_bytes - render.size_bytes)
        def cancelled():
            state = store.get_run(run_id) or {}
            return state.get("state") != "review" or state.get("cancel_requested", True)
        tools = ToolRunner(limits=measurement_limits, cancelled=cancelled)
        media_tools = tools.run("ffmpeg", ["-version"], cwd=root, timeout=10, output_limit=16_384)
        version = media_tools.decode("ascii", errors="strict").splitlines()[0]
        _require(version.startswith("ffmpeg version ") and len(version) <= 256, "MIX_LOUDNESS_METADATA",
                 "The installed media tool did not identify its version.")
        mix = None
        with TemporaryDirectory(prefix="mix-evidence-", dir=root) as work:
            snapshot = Path(work) / "render.mp4"
            # Opened regular files are authenticated as they are copied; the decoder
            # never sees the mutable retained pathname.
            _read_verified(asset_store, render, limit=limits.max_input_bytes, destination=snapshot)
            def assess_pcm(path, meta):
                nonlocal mix
                mix = _measure_windows(path, meta, timeline, tools.cancelled)
                mix["loudness"] = _measure_loudness(path, mix, tools, measurement_limits)
                # The callback's existing metadata slot is reserved for #82.
                # This separate offline report must not reuse that field.
                return None
            measured = validate_export(snapshot, timeline, runner=tools, limits=measurement_limits,
                                       verify_decoded_audio=assess_pcm)
            if include_true_peak and mix is not None:
                mix["true_peak"] = _measure_native_true_peak(snapshot, mix["program_samples_per_channel"], tools)
                mix["true_peak_measured"] = True
        current_revision, *current_bindings = _completed_mix_snapshot(store, run_id)
        _require(mix is not None and measured["artifact_sha256"] == render.sha256
                 and current_revision.digest == revision.digest
                 and tuple(current_bindings) == (complete, artifacts, producer_requests),
                 "MIX_EVIDENCE_PIN",
                 "The offline run or its retained render changed during measurement.")
        result = {"schema_version": TRUE_PEAK_SCHEMA if include_true_peak else SCHEMA, "execution_sha256": revision.digest, "timeline_sha256": timeline_digest,
                  "artifacts": {name: {"revision_id": a.revision_id, "sha256": a.sha256,
                                        "producer_request_sha256": producer_requests[name]}
                                for name, a in artifacts.items()},
                  "sources": sources, "native_audio_policy": "mute_all", "audio_policy": timeline["audio_policy"],
                  "ffmpeg_version": version, "loudness_method": "ffmpeg-ebur128-integrated-metadata-v1",
                  "aac_silence_interior_guard_samples": _EDGE_SAMPLES,
                  "aac_silence_interior_peak_exclusive_s16": _QUIET_CEILING,
                  "speech_timing_evidence": speech_timing, "mix": mix,
                  "creative_quality": "not_assessed", "provider_dispatch_authorized": False}
        return {**result, "report_sha256": digest_json(result)}
    except MediaError:
        raise
    except (Conflict, IndexError, OSError, KeyError, TypeError, ValueError):
        raise MediaError("MIX_EVIDENCE_UNAVAILABLE", "The saved offline mix evidence could not be inspected.") from None

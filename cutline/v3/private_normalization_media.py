"""Bounded exact local narration normalization media for the separate private pin."""
from dataclasses import asdict
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .hard_cut_final_audio_clock import observe_private_decoded_audio_clock
from .hard_cut_final_waveform import observe_private_waveform
from .hard_cut_native_audio_observer import _audio_probe_args, _read_pcm
from .hard_cut_native_gain_evidence import observe_private_normalization_attenuation
from .hard_cut_native_normalize import _check, _live, _sealed_bytes
from .media_probe import DEFAULT_LIMITS, ToolRunner, disk_preflight
from .mix_evidence import _LOUDNESS, _METER_BLOCK, _parse_true_peak, _MAX_TRUE_PEAK_BYTES
from .offline_narration_gain import attenuate_offline_fixture_narration
from .private_gain_media import (_CANDIDATE, _MOV, _MP4_LIMIT, _PARENT, _PCM, _WAV,
    _native_video_frames, _prepare_gain_source, _same_native_stream_profile, _write_program_wav)
from .private_gain_vault import existing_private_gain_directory
from .private_narration_normalization import (ProgrammeLevels, Q15_UNITY, prepare_normalization,
    require_trial_levels)


_BLOCK = 4800  # Exact 100 ms at 48 kHz.
_METER_CAP = 393_216


def _tool_versions(runner, cwd):
    pins = {}
    for tool in ("ffmpeg", "ffprobe"):
        raw = runner.run(tool, ["-version"], cwd=cwd, timeout=10, output_limit=16_384)
        _check(raw.startswith((tool + " version ").encode("ascii")), "MIX_NORMALIZATION_TOOLS",
               "The local measurement tools did not identify their versions.")
        pins[tool] = sha256(raw).hexdigest()
    return pins


def _parsed_integrated(raw, expected, allow_partial):
    values = []
    for line in raw.splitlines():
        if found := _METER_BLOCK.fullmatch(line):
            i, pts = map(int, found.groups())
            _check(i == len(values) and pts == i * _BLOCK and i < expected + int(allow_partial)
                   and (not values or values[-1] is not None), "MIX_NORMALIZATION_METER",
                   "The local loudness meter missed a program block.")
            values.append(None)
        elif found := _LOUDNESS.fullmatch(line):
            _check(values and values[-1] is None, "MIX_NORMALIZATION_METER",
                   "The local loudness meter repeated a program block.")
            measured = Decimal(found[1].decode("ascii"))
            _check(-70 <= measured <= 10, "MIX_NORMALIZATION_METER",
                   "The local loudness meter returned invalid levels.")
            values[-1] = measured
        else:
            _check(False, "MIX_NORMALIZATION_METER", "The local loudness meter returned unexpected evidence.")
    _check(expected <= len(values) <= expected + int(allow_partial) and values[-1] is not None,
           "MIX_NORMALIZATION_METER",
           "The local loudness meter did not cover the program.")
    return None if values[expected - 1] == -70 else int(values[expected - 1] * 1000)


def _measure(name, *, samples, pcm_sha, cwd, runner, tag, is_aac=False):
    expected_blocks = samples // _BLOCK
    _check(type(samples) is int and 4 <= expected_blocks <= 600, "MIX_NORMALIZATION_METER",
           "The declared program does not fit the local measurement clock.")
    source = [*_MOV, "-i", name] if is_aac else ["-protocol_whitelist", "file", "-f", "wav", "-i", name]
    cmd = ["-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1", "-xerror", "-err_detect",
           "explode", *source, "-map", "0:a:0"]
    def meter(filters, filename, limit):
        runner.run("ffmpeg", [*cmd, "-af", filters, "-f", "null", "-"], cwd=cwd, timeout=30, file_limit=limit)
        with (cwd / filename).open("rb") as saved:
            raw = saved.read(limit + 1)
        _check(len(raw) <= limit, "MIX_NORMALIZATION_METER", "The bounded level result is too large.")
        return raw

    # Integrated reading uses completed intervals of only real timeline audio.
    # No synthetic true-peak flush samples or AAC codec tail enter this meter.
    i_file = tag + "-integrated.txt"
    bounded = f"atrim=end_sample={samples},asettb=expr=1/48000,asetpts=N,"
    raw_i = meter(bounded + "ebur128=metadata=1:framelog=verbose,"
                  f"ametadata=mode=print:key=lavfi.r128.I:file={i_file}", i_file, _METER_CAP)
    loudness = _parsed_integrated(raw_i, expected_blocks, bool(samples % _BLOCK))
    p_file = tag + "-true-peak.txt"
    blocks = (samples + _BLOCK - 1) // _BLOCK + 1
    padding = blocks * _BLOCK - samples
    raw_peak = meter(f"atrim=end_sample={samples},apad=pad_len={padding},asettb=expr=1/48000,asetpts=N,"
                     f"ebur128=metadata=1:peak=true:framelog=verbose,ametadata=mode=print:file={p_file}",
                     p_file, _MAX_TRUE_PEAK_BYTES)
    peak = _parse_true_peak(raw_peak, blocks, samples)
    return ProgrammeLevels(pcm_sha, samples, loudness, tuple(peak["per_channel_linear_milli_full_scale"]))


def _fingerprint(seal):
    return seal.sha256, seal.size_bytes


def _candidate(cwd, assets, parked, runner):
    timeline, prepared, original = _prepare_gain_source(cwd, assets, parked, runner)
    m = parked.manifest
    _check(original.samples_per_channel == m["duration_frames"] * 1600,
           "MIX_NORMALIZATION_CLOCK", "The original sample clock changed.")
    source_seal = _write_program_wav(cwd, original, runner)
    source_wav = cwd / "original.wav"
    (cwd / _WAV).replace(source_wav)
    source = _measure(source_wav.name, samples=original.samples_per_channel,
                      pcm_sha=original.pcm_sha256, cwd=cwd, runner=runner, tag="source")
    decision = prepare_normalization(source, pcm_sha256=original.pcm_sha256, samples=original.samples_per_channel)
    if decision.gain_q15 == Q15_UNITY:
        target = original
    else:
        target = attenuate_offline_fixture_narration(timeline, prepared,
            expected_plan_sha256=m["mix_plan_sha256"], expected_original_pcm_sha256=m["original_pcm_sha256"],
            placement_id=m["placement_id"], gain_q15=decision.gain_q15)
    target_seal = _write_program_wav(cwd, target, runner)
    measured = _measure(_WAV, samples=target.samples_per_channel, pcm_sha=target.pcm_sha256,
                        cwd=cwd, runner=runner, tag="pre-encode")
    require_trial_levels(measured, pcm_sha256=target.pcm_sha256, samples=target.samples_per_channel, decoded_aac=False)
    if decision.gain_q15 == Q15_UNITY:
        _check(source == measured and source_seal == target_seal, "MIX_NORMALIZATION_EVIDENCE",
               "The unmodified normalization candidate is not byte-identical.")
    _check(_fingerprint(_sealed_bytes(source_wav, source_seal.size_bytes, runner)) == _fingerprint(source_seal)
           and _sealed_bytes(cwd / _WAV, target_seal.size_bytes, runner) == target_seal,
           "MIX_NORMALIZATION_EVIDENCE", "Measured reference bytes changed.")
    report = {"policy": decision.profile, "gain_q15": decision.gain_q15,
              "source_pcm_levels": asdict(source), "pre_encode_pcm_levels": asdict(measured)}
    return original, target, target_seal, report


def _snapshot(asset, assets, cwd, file, runner):
    stat = _sealed_bytes(assets.path(asset, verify=True), _MP4_LIMIT, runner, copy_to=cwd / file)
    _check((stat.sha256, stat.size_bytes) == (asset.sha256, asset.size_bytes),
           "MIX_NORMALIZATION_EVIDENCE", "The exact encoded media bytes changed.")
    return stat


def _spool_root(assets, parent, *, candidate_limit, planned_samples):
    root = existing_private_gain_directory(assets.store.root, "work")
    required = parent.size_bytes + candidate_limit + 2 * (planned_samples * 4 + 44) + 36 * 1024 ** 2
    memory = 6 * ((planned_samples + 1024) * 4) + 32 * DEFAULT_LIMITS.max_tool_output_bytes + 80 * 1024 ** 2
    _check(required <= DEFAULT_LIMITS.max_temporary_bytes and memory <= DEFAULT_LIMITS.max_memory_bytes // 2,
           "MIX_NORMALIZATION_ENVELOPE", "The private trial exceeds its measured-media envelope.")
    disk_preflight(root, required_bytes=required, limits=DEFAULT_LIMITS)
    return root


def render_private_normalization(assets, parked, parent, destination, cancelled):
    """Compute real Render bytes; only the caller's exact local claim may ingest."""
    frames = parked.manifest["duration_frames"]
    samples = frames * 1600
    root = _spool_root(assets, parent, candidate_limit=_MP4_LIMIT, planned_samples=samples)
    runner = ToolRunner(cancelled=cancelled)
    with TemporaryDirectory(prefix="normalization-render-", dir=root) as name:
        cwd = Path(name)
        versions = _tool_versions(runner, cwd)
        source = _snapshot(parent, assets, cwd, _PARENT, runner)
        _, _, adjusted, report = _candidate(cwd, assets, parked, runner)
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", *_MOV, "-i", _PARENT,
            "-protocol_whitelist", "file", "-f", "wav", "-i", _WAV,
            "-map", "0:v:0", "-map", "1:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
            "-c:v", "copy", "-video_track_timescale", "15360", "-c:a", "aac", "-b:a", "256k",
            "-ar", "48000", "-ac", "2", "-threads:a", "1", "-use_editlist", "1", "-f", "mp4", _CANDIDATE],
            cwd=cwd, timeout=60, file_limit=_MP4_LIMIT)
        _same_native_stream_profile(runner, cwd, _CANDIDATE, frames, samples)
        _check(_fingerprint(_sealed_bytes(cwd / _PARENT, source.size_bytes, runner)) == _fingerprint(source)
               and _sealed_bytes(cwd / _WAV, adjusted.size_bytes, runner) == adjusted
               and _tool_versions(runner, cwd) == versions, "MIX_NORMALIZATION_EVIDENCE",
               "The pinned media or measurement tools changed during Render.")
        seal = _sealed_bytes(cwd / _CANDIDATE, _MP4_LIMIT, runner, copy_to=destination)
        return seal, {**report, "tool_versions_sha256": versions}


def verify_private_normalization(assets, parked, parent, child_assets, render_asset, cancelled):
    """Rebuild expected mix independently and check actual committed native AAC."""
    frames = parked.manifest["duration_frames"]
    samples, cap = frames * 1600, (frames * 1600 + 1024) * 4
    root = _spool_root(assets, parent, candidate_limit=render_asset.size_bytes, planned_samples=samples)
    runner = ToolRunner(cancelled=cancelled)
    with TemporaryDirectory(prefix="normalization-verify-", dir=root) as name:
        cwd = Path(name)
        versions = _tool_versions(runner, cwd)
        native = ((_PARENT, _snapshot(parent, assets, cwd, _PARENT, runner)),
                  (_CANDIDATE, _snapshot(render_asset, child_assets, cwd, _CANDIDATE, runner)))
        for file, _ in native:
            _same_native_stream_profile(runner, cwd, file, frames, samples)
        frame_sha = _native_video_frames(runner, cwd, _PARENT, frames)
        _check(frame_sha == _native_video_frames(runner, cwd, _CANDIDATE, frames), "MIX_NORMALIZATION_VIDEO",
               "The actual normalization export changed the prior visual sequence.")
        original, target, adjusted, report = _candidate(cwd, assets, parked, runner)
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-xerror", "-err_detect", "explode",
            "-threads", "1", *_MOV, "-i", _CANDIDATE, "-map", "0:a:0", "-vn",
            "-c:a", "pcm_s16le", "-f", "s16le", _PCM], cwd=cwd, timeout=45, file_limit=cap)
        raw = _sealed_bytes(cwd / _PCM, cap, runner, seal_private_source=True)
        pcm = _read_pcm(cwd / _PCM, raw.size_bytes, runner)
        probe = runner.run("ffprobe", _audio_probe_args(_CANDIDATE, 1), cwd=cwd, timeout=45)
        clock = observe_private_decoded_audio_clock(probe, pcm, sealed_pcm=raw,
            probe_limit_bytes=DEFAULT_LIMITS.max_tool_output_bytes, pcm_limit_bytes=cap)
        if report["gain_q15"] == Q15_UNITY:
            wave = observe_private_waveform(original.pcm_s16le, pcm, reference_pcm_sha256=original.pcm_sha256,
                planned_samples=samples, audio_clock=clock, policy="external_narration", live=lambda: _live(runner))
            _check(wave.outcome == "pinned_waveform_verified", "MIX_NORMALIZATION_WAVEFORM",
                   "The actual unchanged AAC could not be verified against the original narration.")
            waveform = asdict(wave)
        else:
            observed = observe_private_normalization_attenuation(original, target, pcm,
                expected_original_pcm_sha256=parked.manifest["original_pcm_sha256"],
                expected_gain_q15=report["gain_q15"], audio_clock=clock, live=lambda: _live(runner))
            _check(observed.outcome == "gain_verified", "MIX_NORMALIZATION_WAVEFORM",
                   "The actual AAC attenuation could not be verified in both channels.")
            waveform = asdict(observed)
        # Float/native AAC gives true peak without saturation introduced by the
        # independent S16 waveform decoder. Both reads use this exact MP4.
        decoded_sha = sha256(pcm[:samples * 4]).hexdigest()
        final = _measure(_CANDIDATE, samples=samples, pcm_sha=decoded_sha, cwd=cwd,
                         runner=runner, tag="committed-aac", is_aac=True)
        require_trial_levels(final, pcm_sha256=decoded_sha, samples=samples, decoded_aac=True)
        _check(all(_fingerprint(_sealed_bytes(cwd / filename, seal.size_bytes, runner)) == _fingerprint(seal)
                       for filename, seal in native)
               and _sealed_bytes(cwd / _PCM, cap, runner) == raw
               and _sealed_bytes(cwd / _WAV, adjusted.size_bytes, runner) == adjusted
               and _tool_versions(runner, cwd) == versions, "MIX_NORMALIZATION_EVIDENCE",
               "The exact measured media or tool identity changed during Verify.")
        return {"video_frame_sequence_sha256": frame_sha, "video_frames": frames, "program_samples": samples,
                "decoded_samples": clock.audio_samples, "normalization": {**report, "tool_versions_sha256": versions},
                "committed_aac_levels": asdict(final), "waveform": waveform, "outcome": "normalization_verified"}

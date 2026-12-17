"""Hosted #83 offline attenuation; no revised run or new receipt is created."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.hard_cut_final_audio_clock import observe_private_decoded_audio_clock
from cutline.v3.hard_cut_final_waveform import observe_private_waveform
from cutline.v3.hard_cut_native_audio_observer import _audio_probe_args
from cutline.v3.hard_cut_native_normalize import _sealed_bytes
from cutline.v3.media_probe import MediaError, ToolRunner
from cutline.v3.offline_mix_plan import compile_offline_mix_plan
from cutline.v3.offline_narration_gain import PROFILE, attenuate_offline_fixture_narration
from cutline.v3.offline_native_speech import prepare_scoped_fixture_speech
from cutline.v3.offline_pcm_assembly import assemble_offline_fixture_pcm
from cutline.v3.store import V3Store
from cutline.v3.timeline import read_timeline
from test_v3_offline_mix_plan import _timeline
from test_v3_offline_pcm_assembly import _take, _wav
from tools.v3_render_fixture import run_fixture


def _sha(value):
    return sha256(value).hexdigest()


def _gain(timeline, takes, original, **changes):
    return attenuate_offline_fixture_narration(timeline, takes, **{
        "expected_plan_sha256": original.plan_sha256,
        "expected_original_pcm_sha256": original.pcm_sha256,
        "placement_id": "speech", "gain_q15": 24_576, **changes})


class OfflineNarrationGainTests(unittest.TestCase):
    def test_exact_signed_rounding_only_in_selected_narration_and_new_checksum(self):
        timeline = _timeline()
        first = _take(timeline, peak=1001)
        # Add a second whole take to prove the derivative changes only the
        # named placement (including keeping existing exact zero fill).
        original_wav = _wav(45_120, signal=333)
        pcm = struct.pack("<hh", -777, 9) * 49_111
        source = replace(first.source, asset_id="take_two", revision_id="asset_" + "6" * 32,
                         sha256=_sha(original_wav), size_bytes=len(original_wav))
        second = replace(first, source=source, original_wav=original_wav, normalized_pcm_s16le=pcm,
                         normalized_pcm_sha256=_sha(pcm))
        timeline["source_revisions"]["take_two"] = source.revision_id
        timeline["source_hashes"]["take_two"] = source.sha256
        timeline["source_metadata"]["take_two"] = dict(timeline["source_metadata"]["take"])
        timeline["audio"].insert(1, {**timeline["audio"][0], "id": "second_take", "asset_id": "take_two",
                                    "asset_revision_id": source.revision_id, "start_frame": 31})
        timeline["audio"][2].update(start_frame=62, duration_frames=388, sample_count=620_800)
        takes = {"speech": first, "second_take": second}
        frozen = deepcopy(timeline)
        baseline = assemble_offline_fixture_pcm(timeline, takes)
        changed = _gain(timeline, takes, baseline, gain_q15=16_384)
        self.assertEqual(changed, _gain(timeline, takes, baseline, gain_q15=16_384))
        self.assertEqual(changed.profile, PROFILE)
        self.assertEqual(changed.narration_revision_id, first.source.revision_id)
        self.assertEqual(changed.narration_sha256, first.source.sha256)
        self.assertEqual(changed.original_pcm_sha256, baseline.pcm_sha256)
        self.assertNotEqual(changed.pcm_sha256, baseline.pcm_sha256)
        self.assertEqual(changed.pcm_sha256, _sha(changed.pcm_s16le))
        self.assertEqual(changed.output_samples, (0, 49_600))
        self.assertEqual(changed.samples_per_channel, baseline.samples_per_channel)
        self.assertEqual(changed.original_peaks_s16, (1001, 20))
        self.assertEqual(changed.adjusted_peaks_s16, (501, 10))
        self.assertEqual(changed.pcm_s16le[:49_111 * 4], struct.pack("<hh", -501, 10) * 49_111)
        self.assertEqual(changed.pcm_s16le[49_111 * 4:], baseline.pcm_s16le[49_111 * 4:])
        self.assertEqual(timeline, frozen)
        self.assertEqual(assemble_offline_fixture_pcm(timeline, takes), baseline)

    def test_wrong_pins_silence_boost_and_mute_hold(self):
        timeline = _timeline()
        takes = {"speech": _take(timeline)}
        baseline = assemble_offline_fixture_pcm(timeline, takes)
        for overrides, code in (
                ({"gain_q15": True}, "MIX_GAIN_RANGE"),
                ({"gain_q15": 32_769}, "MIX_GAIN_RANGE"),
                ({"gain_q15": 32_768}, "MIX_GAIN_RANGE"),
                ({"gain_q15": 0}, "MIX_GAIN_RANGE"),
                ({"placement_id": "quiet"}, "MIX_GAIN_PLACEMENT"),
                ({"placement_id": "music"}, "MIX_GAIN_PLACEMENT"),
                ({"expected_plan_sha256": "0" * 64}, "MIX_GAIN_PLAN_CHANGED"),
                ({"expected_original_pcm_sha256": "0" * 64}, "MIX_GAIN_SOURCE_CHANGED")):
            with self.subTest(overrides=overrides), self.assertRaises(MediaError) as held:
                _gain(timeline, takes, baseline, **overrides)
            self.assertEqual(held.exception.code, code)


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media tools")
class HostedOfflineNarrationGainTests(unittest.TestCase):
    def test_actual_quieter_aac_matches_retained_take_without_rewriting_old_export(self):
        with TemporaryDirectory() as name, patch("socket.socket", side_effect=AssertionError(
                "The isolated gain fixture cannot use the network")) as network:
            root = Path(name)
            history = root / "original"
            result = run_fixture(history, count=2, silent=False)
            run = result["run_id"]
            store = V3Store(Store(history / "workspace", allow_legacy_key=False, require_existing=True),
                            TrustedScope("offline_fixture", "default"), initialize=False)
            assets = AssetStore(store)
            previous = store.get_run(run)
            revision = store.load_revision(run)
            previous_assets = store.completed_assets(run)
            input_pins = {key: assets.get(value) for key, value in previous_assets.items()}
            for item in input_pins.values():
                assets.path(item, verify=True)
            tech = input_pins["_verification"]
            self.assertEqual(json.loads(assets.path(tech, verify=True).read_bytes())["technical_status"], "pass")
            timeline = read_timeline(assets.path(input_pins["_timeline"], verify=True))
            prepared = prepare_scoped_fixture_speech(run, "voice_placement", asset_store=assets)
            takes = {"voice_placement": prepared.prepared}
            baseline = assemble_offline_fixture_pcm(timeline, takes)
            self.assertEqual((prepared.plan_sha256, baseline.plan_sha256),
                             (compile_offline_mix_plan(timeline)["plan_sha256"],) * 2)
            gained = _gain(timeline, takes, baseline, placement_id="voice_placement")
            self.assertEqual(gained.narration_revision_id, input_pins["voice"].revision_id)
            self.assertEqual(gained.narration_sha256, input_pins["voice"].sha256)
            self.assertEqual(gained.samples_per_channel, timeline["duration_frames"] * 1600)
            self.assertTrue(all(0 < a < b for a, b in zip(gained.adjusted_peaks_s16, gained.original_peaks_s16, strict=True)))
            begin, end = gained.output_samples
            self.assertEqual(gained.pcm_s16le[:begin * 4], baseline.pcm_s16le[:begin * 4])
            self.assertEqual(gained.pcm_s16le[end * 4:], baseline.pcm_s16le[end * 4:])
            self.assertFalse(any(gained.pcm_s16le[end * 4:]))
            self.assertNotEqual(gained.pcm_sha256, baseline.pcm_sha256)

            runner = ToolRunner()
            prefix = ["-nostdin", "-v", "error", "-n", "-xerror", "-threads", "1", "-protocol_whitelist", "file"]
            (root / "reference.pcm").write_bytes(gained.pcm_s16le)
            candidate = root / "gained.m4a"
            runner.run("ffmpeg", [*prefix, "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "reference.pcm",
                "-map", "0:a:0", "-c:a", "aac", "-b:a", "128k", "-f", "mp4", candidate.name],
                cwd=root, timeout=45, file_limit=4 * 1024 * 1024)
            candidate_pin = _sealed_bytes(candidate, 4 * 1024 * 1024, runner)
            pcm = root / "verified.pcm"
            pcm_cap = (gained.samples_per_channel + 1024) * 4
            runner.run("ffmpeg", [*prefix, "-err_detect", "explode", "-f", "mov", "-enable_drefs", "0",
                "-use_absolute_path", "0", "-i", candidate.name, "-map", "0:a:0",
                "-c:a", "pcm_s16le", "-f", "s16le", pcm.name],
                cwd=root, timeout=45, file_limit=pcm_cap)
            decoder_seal = _sealed_bytes(pcm, pcm_cap, runner)
            decoded = pcm.read_bytes()
            probe = runner.run("ffprobe", _audio_probe_args(candidate.name, 1), cwd=root,
                               timeout=45, output_limit=1_048_576)
            self.assertEqual(_sealed_bytes(candidate, 4 * 1024 * 1024, runner), candidate_pin)
            clocks = observe_private_decoded_audio_clock(probe, decoded, sealed_pcm=decoder_seal,
                                                         probe_limit_bytes=1_048_576, pcm_limit_bytes=pcm_cap)
            self.assertEqual((clocks.audio_clock, clocks.audio_first_sample, clocks.audio_rate, clocks.audio_channels),
                             ("continuous", 0, 48_000, 2))
            self.assertTrue(gained.samples_per_channel <= clocks.audio_samples <= gained.samples_per_channel + 1024)
            self.assertTrue(0 < clocks.decoded_peak < max(gained.original_peaks_s16))
            observed = observe_private_waveform(gained.pcm_s16le, decoded,
                reference_pcm_sha256=gained.pcm_sha256, audio_clock=clocks,
                planned_samples=gained.samples_per_channel, policy="external_narration", live=lambda: None)
            self.assertEqual(observed.outcome, "pinned_waveform_verified")
            quiet = end + 4_800  # beyond the AAC transition, not a phoneme boundary test
            self.assertLess(quiet, gained.samples_per_channel)
            self.assertFalse(any(decoded[quiet * 4:gained.samples_per_channel * 4]))

            self.assertEqual(store.get_run(run), previous)
            self.assertEqual(store.load_revision(run), revision)
            self.assertEqual(store.completed_assets(run), previous_assets)
            for key, item in input_pins.items():
                self.assertEqual(assets.get(previous_assets[key]), item)
                assets.path(item, verify=True)
            with store.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            network.assert_not_called()

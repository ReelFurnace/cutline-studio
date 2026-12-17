"""Hosted QA for a real, correctly clocked AAC attenuation counterexample."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.hard_cut_final_audio_clock import PrivateDecodedAudioClock, observe_private_decoded_audio_clock
from cutline.v3.hard_cut_final_waveform import observe_private_waveform
from cutline.v3.hard_cut_native_audio_observer import _audio_probe_args
from cutline.v3.hard_cut_native_gain_evidence import observe_private_narration_gain
from cutline.v3.hard_cut_native_normalize import _sealed_bytes
from cutline.v3.media_probe import MediaError, ToolRunner
from cutline.v3.offline_native_speech import prepare_scoped_fixture_speech
from cutline.v3.offline_pcm_assembly import assemble_offline_fixture_pcm
from cutline.v3.store import V3Store
from cutline.v3.timeline import read_timeline
from test_v3_offline_mix_plan import _timeline
from test_v3_offline_narration_gain import _gain
from test_v3_offline_pcm_assembly import _take
from tools.v3_render_fixture import run_fixture


def _digest(data):
    return sha256(data).hexdigest()


def _unit_clock(data):
    # Numeric control only. The hosted test below uses actual decoded AAC
    # frame observations and retains the independently sealed exact bytes.
    return PrivateDecodedAudioClock("aac", 48_000, 2, 0, "continuous", len(data) // 4, _digest(data),
                                    max(abs(s) for s, in struct.iter_unpack("<h", data)))


def _observe(original, wanted, decoded, clock):
    return observe_private_narration_gain(original, wanted, decoded,
        expected_original_pcm_sha256=original.pcm_sha256, audio_clock=clock, live=lambda: None)


class PrivateGainEvidenceTests(unittest.TestCase):
    def test_independent_channels_and_weak_evidence(self):
        for right in (2000, 20):
            with self.subTest(right=right):
                timeline = _timeline()
                take = _take(timeline)
                signal = struct.pack("<hh", -1000, right) * 49_111
                takes = {"speech": replace(take, normalized_pcm_s16le=signal, normalized_pcm_sha256=_digest(signal))}
                original = assemble_offline_fixture_pcm(timeline, takes)
                wanted = _gain(timeline, takes, original)
                direct = _observe(original, wanted, wanted.pcm_s16le, _unit_clock(wanted.pcm_s16le))
                self.assertEqual(direct.outcome, "gain_verified" if right == 2000 else "inconclusive")
                if right != 2000:
                    self.assertEqual(direct.informative_windows[1], 0)
                    continue
                fault = bytearray(wanted.pcm_s16le)
                for offset in range(2, len(fault), 4):
                    fault[offset:offset + 2] = original.pcm_s16le[offset:offset + 2]
                fault = bytes(fault)
                unadjusted_right = _observe(original, wanted, fault, _unit_clock(fault))
                self.assertEqual((unadjusted_right.outcome, unadjusted_right.reason), ("mismatch", "channel_gain_mismatch"))
                self.assertEqual(unadjusted_right.decoded_energy[0], direct.adjusted_energy[0])
                self.assertEqual(unadjusted_right.decoded_energy[1], direct.original_energy[1])

    def test_changed_reference_with_matching_hashes_does_not_override_gain_math(self):
        timeline = _timeline()
        takes = {"speech": _take(timeline)}
        original = assemble_offline_fixture_pcm(timeline, takes)
        wanted = _gain(timeline, takes, original)
        forged = original.pcm_s16le[:4] + wanted.pcm_s16le[4:]
        bad = replace(wanted, pcm_s16le=forged, pcm_sha256=_digest(forged))
        with self.assertRaises(MediaError) as held:
            _observe(original, bad, forged, _unit_clock(forged))
        self.assertEqual(held.exception.code, "FINAL_GAIN_INPUT")


def _scratch(root, program, n):
    root.mkdir()
    (root / "test.pcm").write_bytes(program)
    runner = ToolRunner()
    common = ["-nostdin", "-v", "error", "-n", "-xerror", "-threads", "1", "-protocol_whitelist", "file"]
    runner.run("ffmpeg", [*common, "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "test.pcm", "-map", "0:a:0",
        "-c:a", "aac", "-b:a", "256k", "-f", "mp4", "test.m4a"], cwd=root, timeout=45, file_limit=4 << 20)
    clip = root / "test.m4a"
    before = _sealed_bytes(clip, 4 << 20, runner)
    cap = (n + 1024) * 4
    runner.run("ffmpeg", [*common, "-err_detect", "explode", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
        "-i", clip.name, "-map", "0:a:0", "-c:a", "pcm_s16le", "-f", "s16le", "verified.pcm"],
        cwd=root, timeout=45, file_limit=cap)
    pcm = root / "verified.pcm"
    seal = _sealed_bytes(pcm, cap, runner)
    decoded = pcm.read_bytes()
    probe = runner.run("ffprobe", _audio_probe_args(clip.name, 1), cwd=root, timeout=45, output_limit=1_048_576)
    clock = observe_private_decoded_audio_clock(probe, decoded, sealed_pcm=seal, probe_limit_bytes=1_048_576,
                                                pcm_limit_bytes=cap)
    if _sealed_bytes(clip, 4 << 20, runner) != before:
        raise AssertionError("Candidate bytes changed around decode.")
    return before.sha256, decoded, clock


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media tools")
class HostedPrivateGainEvidenceTests(unittest.TestCase):
    def test_native_shape_passes_unchanged_audio_but_gain_verification_does_not(self):
        with TemporaryDirectory() as name, patch("socket.socket", side_effect=AssertionError(
                "Gain-evidence fixture cannot use the network")) as network:
            root = Path(name)
            history = root / "original"
            run = run_fixture(history, count=2, silent=False)["run_id"]
            store = V3Store(Store(history / "workspace", allow_legacy_key=False, require_existing=True),
                            TrustedScope("offline_fixture", "default"), initialize=False)
            assets = AssetStore(store)
            old_run, old_revision, old_outputs = store.get_run(run), store.load_revision(run), store.completed_assets(run)
            retained = {name: assets.get(ident) for name, ident in old_outputs.items()}
            for item in retained.values():
                assets.path(item, verify=True)

            timeline = read_timeline(assets.path(retained["_timeline"], verify=True))
            take = prepare_scoped_fixture_speech(run, "voice_placement", asset_store=assets)
            self.assertEqual(take.prepared.source, retained["voice"])
            takes = {"voice_placement": take.prepared}
            original = assemble_offline_fixture_pcm(timeline, takes)
            wanted = _gain(timeline, takes, original, placement_id="voice_placement")
            n = original.samples_per_channel
            a, played_dry, dry_clock = _scratch(root / "unattenuated", original.pcm_s16le, n)
            b, played_gained, wet_clock = _scratch(root / "attenuated", wanted.pcm_s16le, n)
            self.assertNotEqual(a, b)
            for observed in (dry_clock, wet_clock):
                self.assertEqual((observed.audio_clock, observed.audio_first_sample, observed.audio_rate,
                                  observed.audio_channels), ("continuous", 0, 48_000, 2))
                self.assertTrue(n <= observed.audio_samples <= n + 1024)
            self.assertEqual(dry_clock.audio_samples, wet_clock.audio_samples)

            # A real counterexample: both carry the same speech shape and
            # pass existing waveform+timing checks on the gain reference.
            for playing, clock in ((played_dry, dry_clock), (played_gained, wet_clock)):
                shape = observe_private_waveform(wanted.pcm_s16le, playing,
                    reference_pcm_sha256=wanted.pcm_sha256, audio_clock=clock, planned_samples=n,
                    policy="external_narration", live=lambda: None)
                self.assertEqual(shape.outcome, "pinned_waveform_verified", shape.reason)
            pass_gain = _observe(original, wanted, played_gained, wet_clock)
            fail_gain = _observe(original, wanted, played_dry, dry_clock)
            self.assertEqual(pass_gain.outcome, "gain_verified")
            self.assertEqual((fail_gain.outcome, fail_gain.reason), ("mismatch", "channel_gain_mismatch"))
            self.assertEqual(pass_gain.informative_windows, fail_gain.informative_windows)
            self.assertTrue(all(attenuated < untreated for attenuated, untreated in
                                zip(pass_gain.decoded_energy, fail_gain.decoded_energy, strict=True)))

            self.assertEqual(store.get_run(run), old_run)
            self.assertEqual(store.load_revision(run), old_revision)
            self.assertEqual(store.completed_assets(run), old_outputs)
            for item in retained.values():
                assets.path(item, verify=True)
            with store.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            network.assert_not_called()

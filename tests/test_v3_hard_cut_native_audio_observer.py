"""Hosted synthetic native AAC-clock observation, never a publication test."""
import hashlib
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.hard_cut_commands import plan_hard_cuts
from cutline.v3.hard_cut_native_audio_observer import _audio_probe_args, _collect_retained_aac_clock
from cutline.v3.hard_cut_native_mux import _rehearse_native_hard_cut_audio_clock
from cutline.v3.hard_cut_native_normalize import _sealed_bytes
from cutline.v3.measured_edit import REQUEST_SCHEMA, persist_measured_edit, reopen_measured_edit
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, probe_video
from cutline.v3.store import V3Store
from test_v3_measured_edit import _audio, _pin, _track


class PrivateNativeAACProbeArgvTests(unittest.TestCase):
    def test_decoded_aac_probe_selects_only_pinned_entries(self):
        # Section-specific entries enable these rows; no broad filters that
        # could enable stream tags, dispositions or other nested records.
        self.assertEqual(_audio_probe_args("candidate.mp4", 2), [
            "-v", "error", "-threads", "2", "-protocol_whitelist", "file",
            "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-select_streams", "a:0",
            "-show_entries", "stream=index,codec_type,codec_name,time_base,sample_rate,channels:"
                             "frame=media_type,stream_index,pts,best_effort_timestamp,nb_samples",
            "-of", "json=compact=1", "candidate.mp4",
        ])


@unittest.skipUnless(all(shutil.which(x) for x in ("ffmpeg", "ffprobe", "prlimit")),
                     "native fixtures are verified only in hosted CI")
class PrivateNativeAACClockHosted(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.network = self.enterContext(patch("socket.socket",
                                         side_effect=AssertionError("Synthetic AAC observation must not use network")))

    def test_scoped_minimum_length_silent_mux_observes_real_aac_pts_and_pcm(self):
        fixture = self.tmp / "motion.mp4"
        ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi",
            "-i", "testsrc2=size=160x240:rate=24:duration=15", "-an", "-c:v", "libx264",
            "-threads", "1", "-preset", "ultrafast", fixture.name], cwd=self.tmp)
        store = V3Store(Store(self.tmp / "workspace"), TrustedScope("owner", "default"))
        assets = AssetStore(store)
        video = assets.ingest(fixture, asset_id="moving", kind="video", metadata=probe_video(fixture),
                              provenance="synthetic_offline")
        request = {"schema_version": REQUEST_SCHEMA,
                   "duration": {"minimum_frames": 450, "maximum_frames": None, "target_frames": None},
                   "video": _track((125, 325)), "audio": [_audio("quiet", 0, 450)],
                   "sources": {"moving": _pin(video)}, "caption_run_id": None}
        saved, compiled = persist_measured_edit(request, asset_store=assets)
        edit = reopen_measured_edit(saved.revision_id, compiled.digest, asset_store=assets)
        recipe = plan_hard_cuts(edit, revision_sizes={video.revision_id: video.size_bytes})
        scratch = assets.private_directory("work")
        before = set(scratch.iterdir())
        report = _rehearse_native_hard_cut_audio_clock(edit, asset_store=assets,
                                                      expected_recipe_sha256=recipe.sha256)
        clock = report.audio
        self.assertEqual((clock.audio_codec, clock.audio_rate, clock.audio_channels), ("aac", 48_000, 2))
        self.assertEqual((clock.audio_clock, clock.audio_first_sample, clock.decoded_peak), ("continuous", 0, 0))
        self.assertEqual(clock.audio_samples, report.rehearsal.decoded_audio_samples_per_channel)
        self.assertLessEqual(450 * 1600, clock.audio_samples)
        self.assertLessEqual(clock.audio_samples, 450 * 1600 + 1024)
        self.assertEqual(clock.decoded_pcm_sha256, hashlib.sha256(bytes(clock.audio_samples * 4)).hexdigest())
        self.assertEqual(set(scratch.iterdir()), before)
        self.assertEqual(store.list_runs(), [])
        self.assertFalse(hasattr(report, "path"))
        self.network.assert_not_called()

    def test_short_real_aac_frames_reject_self_consistent_seal_of_short_pcm(self):
        # Actual closed MOV and strict raw decode, not a mocked probe. This
        # lower-level fixture creates only an audio stream on purpose and
        # does not claim the full mux profile or a candidate receipt.
        runner = ToolRunner()
        candidate, pcm = self.tmp / "candidate.mp4", self.tmp / "verified.pcm"
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi",
            "-i", "sine=frequency=440:sample_rate=48000:duration=0.125", "-map", "0:a:0",
            "-ac", "2", "-c:a", "aac", "-f", "mp4", candidate.name], cwd=self.tmp, file_limit=65_536)
        runner.run("ffmpeg", ["-nostdin", "-n", "-xerror", "-err_detect", "explode",
            "-v", "error", "-threads", str(DEFAULT_LIMITS.threads), "-protocol_whitelist", "file",
            "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-i", candidate.name,
            "-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", "-f", "s16le", pcm.name],
            cwd=self.tmp, file_limit=65_536)
        valid = pcm.read_bytes()
        self.assertGreater(len(valid), 4)
        # Simulate a stage retaining incomplete PCM with a self-consistent
        # seal. Only genuine decoded-frame sample coverage can catch it.
        pcm.write_bytes(valid[:-4])
        recipe = SimpleNamespace(media_limits=DEFAULT_LIMITS, verification_pcm_limit_bytes=65_536,
                    planned_audio_samples=6000, mux=SimpleNamespace(output_name=candidate.name, file_limit_bytes=65_536))
        attempt = SimpleNamespace(cwd=self.tmp, recipe=recipe, runner=runner)
        candidate_seal = _sealed_bytes(candidate, 65_536, runner)
        pcm_seal = _sealed_bytes(pcm, 65_536, runner)
        with self.assertRaises(MediaError) as error:
            _collect_retained_aac_clock(attempt, candidate_seal, pcm_seal)
        self.assertEqual(error.exception.code, "FINAL_AUDIO_PCM_COUNT")
        self.network.assert_not_called()

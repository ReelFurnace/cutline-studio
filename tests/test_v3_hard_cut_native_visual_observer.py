"""Hosted native synthetic #87 cut crops, with numeric framehash controls."""
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.hard_cut_commands import plan_hard_cuts
from cutline.v3.hard_cut_final_evidence import BoundaryMarker
from cutline.v3.hard_cut_native_audio_observer import _collect_retained_aac_clock
from cutline.v3.hard_cut_native_mux import (
    _rehearse_native_hard_cut_av_witness, _rehearse_native_hard_cut_paired_witness,
    _rehearse_native_hard_cut_visual_markers,
)
from cutline.v3.hard_cut_native_visual_observer import _crop_args, _native_ticks
from cutline.v3.measured_edit import REQUEST_SCHEMA, persist_measured_edit, reopen_measured_edit
from cutline.v3.media_probe import MediaError, ToolRunner, probe_video
from cutline.v3.store import V3Store
from test_v3_measured_edit import _audio, _pin, _track


class MarkerFramehashContractTests(unittest.TestCase):
    def test_independent_actual_packet_ticks_and_crop_digests_are_both_required(self):
        pixels = bytes(256) + bytes([255]) * 256
        digests = [hashlib.sha256(pixels[i:i + 256]).hexdigest() for i in (0, 256)]
        header = ("#format: frame checksums\n#version: 2\n#hash: SHA256\n#software: synthetic example\n"
                  "#tb 0: 1/15360\n#media_type 0: video\n#codec_id 0: rawvideo\n"
                  "#dimensions 0: 16x16\n#sar 0: 1/1\n#stream#, dts, pts, duration, size, hash\n")
        rows = f"0, 0, 0, 512, 256, {digests[0]}\n0, 512, 512, 512, 256, {digests[1]}\n"
        self.assertEqual(_native_ticks((header + rows).encode(), pixels, (0, 1)), (0, 512))
        for wrong in ((header + rows).replace("512, 512, 512", "511, 511, 512"),
                      (header + rows).replace(digests[1], digests[0]),
                      (header + rows).replace("1/15360", "1/30")):
            with self.subTest(wrong=wrong), self.assertRaises(MediaError) as error:
                _native_ticks(wrong.encode(), pixels, (0, 1))
            self.assertEqual(error.exception.code, "FINAL_MARKER_NATIVE_CLOCK")


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "native synthetic markers are hosted CI fixtures")
class PrivateNativeCutMarkersHosted(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Synthetic cut markers cannot access network")))
        self.store = V3Store(Store(self.root / "workspace"), TrustedScope("owner", "default"))
        self.assets = AssetStore(self.store)

    def visual(self, name, code, *, tail=None, duration=7.5):
        # Completely separate source authorship at 30fps; classification
        # never receives these code numbers or the intended mutations.
        def boxes(tag, *, ending=False):
            bright = {0, 2, 3, 6 + tag, *(11 + n for n in range(5) if n != tag)}
            end = ":enable='eq(n,224)'" if ending else ""
            return [f"drawbox=x={352 + (i % 4) * 4}:y={632 + (i // 4) * 4}:"
                    f"w=4:h=4:color={'white' if i in bright else 'black'}:t=fill{end}" for i in range(16)]

        filters = boxes(code)
        if tail == "unmarked":
            filters.append("drawbox=x=352:y=632:w=16:h=16:color=gray:t=fill:enable='eq(n,224)'")
        elif tail is not None:
            filters.extend(boxes(tail, ending=True))
        path = self.root / f"{name}.mp4"
        ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
            f"color=c=gray:size=720x1280:rate=30:duration={duration}", "-an", "-vf", ",".join(filters),
            "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-crf", "18", "-bf", "0",
            "-pix_fmt", "yuv420p", "-video_track_timescale", "15360", path.name], cwd=self.root)
        return self.assets.ingest(path, asset_id=name, kind="video", metadata=probe_video(path),
                                  provenance="synthetic_offline")

    def rehearsal(self, a, b):
        track = _track((225, 225))
        track[0]["source_id"] = "first"
        track[1].update(source_id="second", repeat_of=None)
        request = {"schema_version": REQUEST_SCHEMA,
                   "duration": {"minimum_frames": 450, "maximum_frames": None, "target_frames": None},
                   "video": track, "audio": [_audio("quiet", 0, 450)],
                   "sources": {"first": _pin(a), "second": _pin(b)}, "caption_run_id": None}
        saved, compiled = persist_measured_edit(request, asset_store=self.assets)
        edit = reopen_measured_edit(saved.revision_id, compiled.digest, asset_store=self.assets)
        recipe = plan_hard_cuts(edit, revision_sizes={pin.revision_id: pin.size_bytes for pin in (a, b)})
        scratch = self.assets.private_directory("work")
        contents = set(scratch.iterdir())
        report = _rehearse_native_hard_cut_visual_markers(edit, asset_store=self.assets,
                                                         expected_recipe_sha256=recipe.sha256)
        self.assertEqual(report.markers.candidate_sha256, report.rehearsal.candidate.sha256)
        self.assertEqual(report.markers.candidate_bytes, report.rehearsal.candidate.size_bytes)
        self.assertEqual(set(scratch.iterdir()), contents)
        self.assertEqual(self.store.list_runs(), [])
        self.assertFalse(hasattr(report, "path"))
        self.network.assert_not_called()
        return report.markers

    def test_actual_clean_cut_neighbors_are_bound_to_independent_source_marks(self):
        result = self.rehearsal(self.visual("first", 4), self.visual("second", 1))
        self.assertEqual(result.status, "classified")
        self.assertEqual(result.samples, tuple(BoundaryMarker(frame * 512, slot)
                         for frame, slot in ((0, 0), (224, 0), (225, 1), (449, 1))))
        self.assertEqual((result.missing_ticks, result.unknown_ticks, result.wrong_ticks), ((), (), ()))

    def test_actual_wrong_known_neighbor_and_unmarked_tail_stay_distinguishable(self):
        result = self.rehearsal(self.visual("first", 4, tail=1), self.visual("second", 1, tail="unmarked"))
        self.assertEqual(result.status, "wrong_known_marker")
        self.assertIn(BoundaryMarker(224 * 512, 1), result.samples)
        self.assertEqual(result.wrong_ticks, (224 * 512,))
        self.assertEqual(result.unknown_ticks, (449 * 512,))
        self.assertEqual(result.missing_ticks, ())

    def joint_fixture(self):
        lengths = (121, 159, 170)
        assets = {f"part_{slot}": self.visual(f"part_{slot}", code, duration=6)
                  for slot, code in enumerate((4, 0, 2))}
        video = _track(lengths)
        for row, name in zip(video, assets, strict=True):
            row.update(source_id=name, repeat_of=None)
        request = {"schema_version": REQUEST_SCHEMA,
                   "duration": {"minimum_frames": 450, "maximum_frames": None, "target_frames": None},
                   "video": video, "audio": [_audio("quiet", 0, 450)],
                   "sources": {name: _pin(asset) for name, asset in assets.items()}, "caption_run_id": None}
        saved, compiled = persist_measured_edit(request, asset_store=self.assets)
        edit = reopen_measured_edit(saved.revision_id, compiled.digest, asset_store=self.assets)
        recipe = plan_hard_cuts(edit, revision_sizes={a.revision_id: a.size_bytes for a in assets.values()})
        return edit, recipe, tuple(assets.values())

    def joint_rehearsal(self, edit, recipe, assets, *, paired=False):
        scratch = self.assets.private_directory("work")
        before = set(scratch.iterdir())
        try:
            rehearse = _rehearse_native_hard_cut_paired_witness if paired else _rehearse_native_hard_cut_av_witness
            return rehearse(edit, asset_store=self.assets, expected_recipe_sha256=recipe.sha256)
        finally:
            self.assertEqual(set(scratch.iterdir()), before)
            self.assertEqual(self.store.list_runs(), [])
            for asset in assets:
                self.assets.path(asset, verify=True)
            self.network.assert_not_called()

    def test_joint_witness_observes_one_owned_candidate_with_uneven_cuts_and_actual_aac(self):
        witness = self.joint_rehearsal(*self.joint_fixture())
        rehearsal, audio, markers = witness.rehearsal, witness.audio, witness.markers
        self.assertEqual((rehearsal.video_frames, rehearsal.exclusive_video_end_ticks), (450, 230400))
        self.assertEqual(rehearsal.audio_program_samples_per_channel, 720000)
        self.assertEqual((audio.audio_codec, audio.audio_rate, audio.audio_channels), ("aac", 48000, 2))
        self.assertEqual((audio.audio_clock, audio.audio_first_sample, audio.decoded_peak), ("continuous", 0, 0))
        self.assertEqual(audio.audio_samples, rehearsal.decoded_audio_samples_per_channel)
        self.assertLessEqual(720000, audio.audio_samples)
        self.assertLessEqual(audio.audio_samples, 721024)
        self.assertEqual(audio.decoded_pcm_sha256, hashlib.sha256(bytes(audio.audio_samples * 4)).hexdigest())
        self.assertEqual((markers.candidate_sha256, markers.candidate_bytes),
                         (rehearsal.candidate.sha256, rehearsal.candidate.size_bytes))
        self.assertEqual(markers.status, "classified")
        self.assertEqual(markers.samples, tuple(BoundaryMarker(tick, slot) for tick, slot in
                         ((0, 0), (61440, 0), (61952, 1), (142848, 1), (143360, 2), (229888, 2))))
        self.assertEqual((markers.missing_ticks, markers.unknown_ticks, markers.wrong_ticks), ((), (), ()))
        self.assertFalse(hasattr(witness, "path"))

    def test_paired_witness_binds_explicit_zero_wave_and_vtt_to_the_same_native_candidate(self):
        report = self.joint_rehearsal(*self.joint_fixture(), paired=True)
        av, captions, wave = report.av, report.captions, report.waveform
        self.assertEqual((wave.outcome, wave.reason, wave.active_windows),
                         ("declared_silence_verified", "zero_program_and_tail", 0))
        self.assertEqual((wave.reference_pcm_sha256, wave.decoded_pcm_sha256, wave.decoded_samples_per_channel),
                         (av.rehearsal.mixed_pcm_sha256, av.audio.decoded_pcm_sha256, av.audio.audio_samples))
        self.assertEqual((captions.coverage, captions.cue_count, captions.last_cue_end_ms), ("not_applicable", 0, 0))
        self.assertEqual((av.markers.status, av.markers.candidate_sha256), ("classified", av.rehearsal.candidate.sha256))
        self.assertFalse(hasattr(report, "path"))

    def test_joint_witness_rejects_a_real_one_frame_observation_shift(self):
        fixture = self.joint_fixture()
        actual = []

        def shifted(name, frames, threads):
            if name == "candidate.mp4":
                frames = tuple(122 if frame == 121 else frame for frame in frames)
            return _crop_args(name, frames, threads)

        def record_observed_pts(framehash, pixels, requested):
            if 121 in requested:
                rows = [line for line in framehash.splitlines() if line and not line.startswith(b"#")]
                actual.extend(int(row.split(b",")[2]) for row in rows)
            return _native_ticks(framehash, pixels, requested)

        with patch("cutline.v3.hard_cut_native_visual_observer._crop_args", side_effect=shifted), \
             patch("cutline.v3.hard_cut_native_visual_observer._native_ticks", side_effect=record_observed_pts), \
             self.assertRaises(MediaError) as error:
            self.joint_rehearsal(*fixture)
        self.assertEqual(error.exception.code, "FINAL_MARKER_NATIVE_CLOCK")
        self.assertEqual(actual, [0, 61440, 62464, 142848, 143360, 229888])

    def test_joint_witness_rejects_byte_identical_replacement_between_observers(self):
        fixture = self.joint_fixture()
        original_audio = []

        def replace_after_audio(attempt, candidate, pcm):
            audio = _collect_retained_aac_clock(attempt, candidate, pcm)
            original_audio.append(audio.decoded_pcm_sha256)
            path = attempt.cwd / attempt.recipe.mux.output_name
            replacement = path.with_suffix(".replacement")
            shutil.copyfile(path, replacement)
            self.assertEqual(hashlib.sha256(replacement.read_bytes()).hexdigest(), candidate.sha256)
            replacement.replace(path)
            return audio

        with patch("cutline.v3.hard_cut_native_audio_observer._collect_retained_aac_clock",
                   side_effect=replace_after_audio), self.assertRaises(MediaError) as error:
            self.joint_rehearsal(*fixture)
        self.assertEqual(error.exception.code, "FINAL_AV_CUSTODY")
        self.assertEqual(len(original_audio), 1)

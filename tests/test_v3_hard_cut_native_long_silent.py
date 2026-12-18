"""Hosted #84/#86 native long-silence fixture; no production or network path."""
from dataclasses import replace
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
from cutline.v3.hard_cut_commands import _plan_private_long_silent_hard_cuts, plan_hard_cuts
from cutline.v3.hard_cut_native_long_silent import _rehearse_private_long_silent, _write_serial_join
from cutline.v3.hard_cut_native_mux import _inspect_candidate, rehearse_native_hard_cut
from cutline.v3.measured_edit import REQUEST_SCHEMA, legacy_cut_projection, persist_measured_edit, reopen_measured_edit
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, probe_video
from cutline.v3.store import V3Store
from test_v3_measured_edit import _audio, _pin, _track


class PrivateSerialJoinContractTests(unittest.TestCase):
    def test_control_file_contains_only_fixed_ordered_aliases_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as directory:
            attempt = SimpleNamespace(cwd=Path(directory), runner=ToolRunner(),
                recipe=SimpleNamespace(normalize=(SimpleNamespace(output_name="normalized_000.mp4"),
                                                  SimpleNamespace(output_name="normalized_001.mp4")),
                                       media_limits=DEFAULT_LIMITS))
            path, seal = _write_serial_join(attempt)
            expected = b"ffconcat version 1.0\nfile normalized_000.mp4\nfile normalized_001.mp4\n"
            self.assertEqual(path.read_bytes(), expected)
            self.assertEqual((seal.sha256, seal.size_bytes), (hashlib.sha256(expected).hexdigest(), len(expected)))
            with self.assertRaises(MediaError) as overwrite:
                _write_serial_join(attempt)
            self.assertEqual(overwrite.exception.code, "LONG_SILENT_JOIN")
            self.assertEqual(path.read_bytes(), expected)
            for aliased in ("../input.mp4", "https://example.invalid/input.mp4", "normalized_001.mp4",
                            "normalized_000.mp4\noption enable_drefs 1"):
                attempt.recipe.normalize = (SimpleNamespace(output_name=aliased), attempt.recipe.normalize[1])
                with self.subTest(aliased=aliased), self.assertRaises(MediaError) as rejected:
                    _write_serial_join(attempt)
                self.assertEqual(rejected.exception.code, "LONG_SILENT_JOIN")
                self.assertEqual(path.read_bytes(), expected)


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "native long media evidence runs in hosted CI")
class PrivateLongSilentHostedTests(unittest.TestCase):
    def test_minimum_only_five_uneven_moving_shots_decode_to_a_true_61_seconds(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("No fixture network")))
        store = V3Store(Store(root / "workspace"), TrustedScope("owner", "default"))
        assets = AssetStore(store)
        sources = {}
        lengths = (315, 390, 333, 372, 420)
        for n, (size, rate) in enumerate((("160x240", 24), ("180x320", 25), ("200x280", 30),
                                          ("144x256", 24), ("176x288", 30))):
            name = f"moving_{n}"
            path = root / f"{name}.mp4"
            ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                f"testsrc2=size={size}:rate={rate}:duration=15", "-an", "-c:v", "libx264",
                "-threads", "1", "-preset", "ultrafast", path.name], cwd=root)
            sources[name] = assets.ingest(path, asset_id=name, kind="video", metadata=probe_video(path),
                                          provenance="synthetic_offline")
        sizes = {a.revision_id: a.size_bytes for a in sources.values()}

        def persisted(slot_lengths, *, maximum=None):
            video = _track(slot_lengths)
            for row, name in zip(video, sources, strict=True):
                row.update(source_id=name, repeat_of=None)
            request = {"schema_version": REQUEST_SCHEMA,
                       "duration": {"minimum_frames": 1801, "maximum_frames": maximum, "target_frames": None},
                       "video": video, "audio": [_audio("quiet", 0, sum(slot_lengths))],
                       "sources": {key: _pin(asset) for key, asset in sources.items()}, "caption_run_id": None}
            saved, compiled = persist_measured_edit(request, asset_store=assets)
            return reopen_measured_edit(saved.revision_id, compiled.digest, asset_store=assets)

        edit = persisted(lengths)
        recipe = _plan_private_long_silent_hard_cuts(edit, revision_sizes=sizes)
        self.assertEqual(recipe.mux.expected_video_frames, 1830)
        self.assertEqual(recipe.planned_audio_samples, 2_928_000)
        self.assertEqual(recipe.media_limits, DEFAULT_LIMITS)
        self.assertEqual((recipe.mux.timeout_seconds, recipe.operation_timeout_seconds), (142, 300))
        short_process = _plan_private_long_silent_hard_cuts(edit, revision_sizes=sizes,
            limits=replace(DEFAULT_LIMITS, max_process_seconds=85))
        self.assertEqual((short_process.mux.timeout_seconds, short_process.operation_timeout_seconds), (85, 300))
        short_total = _plan_private_long_silent_hard_cuts(edit, revision_sizes=sizes,
            limits=replace(DEFAULT_LIMITS, max_operation_seconds=100))
        self.assertEqual((short_total.mux.timeout_seconds, short_total.operation_timeout_seconds), (100, 100))
        argv = recipe.mux.argv
        self.assertEqual(recipe.profile, "offline-vertical-private-silent-61s-hard-cut-argv-v2")
        self.assertNotIn("-movie_timescale", argv)
        self.assertEqual(argv.count("-i"), 2)
        self.assertNotIn("-filter_complex", argv)
        self.assertEqual(argv[argv.index("-format_whitelist") + 1], "concat,mov")
        self.assertEqual(argv[argv.index("-safe") + 1], "1")
        self.assertEqual(argv[argv.index("-vf") + 1], "settb=1/30,setpts=N")
        self.assertGreater(sum(lengths), edit.to_dict()["request"]["duration"]["minimum_frames"])
        with self.assertRaises(MediaError) as error:
            legacy_cut_projection(edit)
        self.assertEqual(error.exception.code, "EDIT_RENDERER_UNSUPPORTED")
        with self.assertRaises(MediaError) as error:
            plan_hard_cuts(edit, revision_sizes=sizes)
        self.assertEqual(error.exception.code, "RENDER_PLAN_PROFILE")
        with patch("cutline.v3.hard_cut_native_mux._open_normalized_attempt",
                   side_effect=AssertionError("Public/legacy mode cannot enter the 61-second lab")):
            with self.assertRaises(MediaError) as error:
                rehearse_native_hard_cut(edit, asset_store=assets, expected_recipe_sha256=recipe.sha256)
            self.assertEqual(error.exception.code, "RENDER_PLAN_PROFILE")
        too_long = persisted((*lengths[:-1], lengths[-1] + 1))
        bounded = persisted(lengths, maximum=1830)
        with patch("cutline.v3.hard_cut_native_long_silent._open_normalized_attempt",
                   side_effect=AssertionError("A rejected profile cannot start native work")):
            for candidate, caps, expected in (
                    (too_long, DEFAULT_LIMITS, "RENDER_PLAN_PROFILE"),
                    (bounded, DEFAULT_LIMITS, "RENDER_PLAN_LONG_SILENT"),
                    (edit, replace(DEFAULT_LIMITS, max_frames=1829), "RENDER_PLAN_PROFILE"),
                    (edit, replace(DEFAULT_LIMITS, max_duration_seconds=59), "RENDER_PLAN_PROFILE"),
                    (edit, replace(DEFAULT_LIMITS, max_temporary_bytes=1024), "RENDER_PLAN_RESOURCE")):
                with self.subTest(reason=expected), self.assertRaises(MediaError) as error:
                    _rehearse_private_long_silent(candidate, asset_store=assets,
                                                  expected_recipe_sha256=recipe.sha256, limits=caps)
                self.assertEqual(error.exception.code, expected)

        # A test-only observer obtains two actual native presentation samples
        # inside each slot, not apparent motion asserted by the input manifest.
        # The production-disabled rehearsal still exercises strict full decode.
        pts = []
        hashes = []
        anchors = []
        cursor = 0
        for n in lengths:
            anchors.extend((cursor + n // 3, cursor + 2 * n // 3))
            cursor += n

        def inspect_with_motion(attempt, candidate, silent):
            facts = _inspect_candidate(attempt, candidate, silent)
            expr = "+".join(f"eq(n\\,{ordinal})" for ordinal in anchors)
            wire = attempt.runner.run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
                "-copyts", "-threads", str(attempt.runner.limits.threads), "-protocol_whitelist", "file",
                "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-i", candidate.name,
                "-map", "0:v:0", "-an", "-filter_threads", "1", "-vf", f"select={expr},scale=64:64,format=gray",
                "-c:v", "rawvideo", "-threads:v", "1", "-fps_mode:v", "passthrough",
                "-enc_time_base:v", "1:15360", "-frames:v", str(len(anchors)), "-f", "framehash",
                "-hash", "sha256", "-"], cwd=attempt.cwd, timeout=45, output_limit=4096)
            rows = wire.decode("ascii").splitlines()
            self.assertIn("#tb 0: 1/15360", rows)
            for row in (line for line in rows if line and not line.startswith("#")):
                stream, _, tick, _, extent, digest = (part.strip() for part in row.split(","))
                self.assertEqual((stream, int(extent), len(digest)), ("0", 64 * 64, 64))
                pts.append(int(tick))
                hashes.append(digest)
            return facts

        scratch = assets.private_directory("work")
        before = set(scratch.iterdir())
        with patch("cutline.v3.hard_cut_native_long_silent._inspect_candidate", side_effect=inspect_with_motion):
            report = _rehearse_private_long_silent(edit, asset_store=assets, expected_recipe_sha256=recipe.sha256)
        self.assertEqual((report.edit_sha256, report.recipe_sha256), (edit.digest, recipe.sha256))
        self.assertEqual(report.slot_frames, lengths)
        self.assertEqual((report.video_frames, report.exclusive_video_end_ticks), (1830, 936960))
        self.assertEqual(pts, [n * 512 for n in anchors])
        self.assertEqual(len(hashes), 10)
        self.assertTrue(all(hashes[n] != hashes[n + 1] for n in range(0, 10, 2)))
        self.assertEqual(report.program_samples_per_channel, 2_928_000)
        self.assertLessEqual(report.program_samples_per_channel, report.decoded_samples_per_channel)
        self.assertLessEqual(report.decoded_samples_per_channel, report.program_samples_per_channel + 1024)
        self.assertEqual(report.strict_decoded_pcm_sha256,
                         hashlib.sha256(bytes(report.decoded_samples_per_channel * 4)).hexdigest())
        self.assertGreater(report.candidate_bytes, 0)
        self.assertEqual(set(scratch.iterdir()), before)
        self.assertEqual(store.list_runs(), [])
        self.assertFalse(hasattr(report, "path"))
        for asset in sources.values():
            assets.path(asset, verify=True)
        network.assert_not_called()

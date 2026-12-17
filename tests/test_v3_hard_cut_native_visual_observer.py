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
from cutline.v3.hard_cut_native_mux import _rehearse_native_hard_cut_visual_markers
from cutline.v3.hard_cut_native_visual_observer import _native_ticks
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

    def visual(self, name, code, *, tail=None):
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
            "color=c=gray:size=720x1280:rate=30:duration=7.5", "-an", "-vf", ",".join(filters),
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

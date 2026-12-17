"""Hosted #87 characterization, not a validator pass or a release decision."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.hard_cut_commands import plan_hard_cuts
from cutline.v3.hard_cut_native_mux import _inspect_candidate
from cutline.v3.hard_cut_native_visual_observer import _collect_retained_visual_boundaries
from cutline.v3.measured_edit import REQUEST_SCHEMA, persist_measured_edit, reopen_measured_edit
from cutline.v3.media_probe import ToolRunner, probe_video, sha256_file
from cutline.v3.store import V3Store
from test_v3_export_native_adverse import _candidate, _ffmpeg, _FASTSTART, _LOCAL_MP4, _manifest


_FRAMES, _CUT = 450, 224
_IN, _OUT = 80, 140
_SIDE, _PIXELS = 32, 32 * 32
_ENCODE = ("-c:v", "libx264", "-threads:v", "1", "-preset", "ultrafast", "-qp", "0",
           "-bf", "0", "-pix_fmt", "yuv420p", "-video_track_timescale", "15360",
           "-fps_mode:v", "passthrough", "-enc_time_base:v", "1:30")


def _source(directory, name, marker):
    white = {0, 2, 3, 6 + marker, *(11 + i for i in range(5) if i != marker)}
    cells = [f"drawbox=x={352 + (i % 4) * 4}:y={632 + (i // 4) * 4}:"
             f"w=4:h=4:color={'white' if i in white else 'black'}:t=fill" for i in range(16)]
    # Keep high-contrast motion spatially separate from the calibrated center code.
    cells.append("drawbox=x=32:y=80:w=288:h=640:color=white:t=fill:enable='lt(mod(n,12),6)'")
    return _candidate(directory, name, color="gray", motion=",".join(cells))


def _two_cut(directory, name, first, second, audio):
    output = directory / name
    graph = (f"[0:v]trim=end_frame={_CUT},setpts=PTS-STARTPTS[a];"
             f"[1:v]trim=end_frame={_FRAMES - _CUT},setpts=PTS-STARTPTS[b];"
             "[a][b]concat=n=2:v=1:a=0,settb=1/30,setpts=N[v]")
    inputs = [arg for path in (first, second, audio) for arg in (*_LOCAL_MP4, "-i", path.name)]
    _ffmpeg(directory, [*inputs, "-filter_complex_threads", "1", "-filter_complex", graph,
                        "-map", "[v]", "-map", "2:a:0", *_ENCODE, "-c:a", "copy", *_FASTSTART, output.name])
    return output


def _variant(directory, name, source, kind):
    output = directory / name
    inputs = [*_LOCAL_MP4, "-i", source.name]
    if kind == "freeze":
        inputs += [*_LOCAL_MP4, "-i", source.name]
        graph = f"[0:v][1:v]freezeframes=first={_IN}:last={_OUT - 1}:replace={_IN - 1}[v]"
    elif kind == "black":
        graph = f"[0:v]drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='between(n,{_IN},{_OUT - 1})'[v]"
    else:
        raise AssertionError("Use only the bounded fixture variants.")
    _ffmpeg(directory, [*inputs, "-filter_complex_threads", "1", "-filter_complex", graph,
                        "-map", "[v]", "-map", "0:a:0", *_ENCODE, "-c:a", "copy", *_FASTSTART, output.name])
    return output


def _full_gray(path, runner):
    cap = _FRAMES * _PIXELS
    decoded = runner.run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
        "-threads", "1", "-filter_threads", "1", *_LOCAL_MP4, "-i", path.name, "-map", "0:v:0", "-an",
        "-vf", f"scale={_SIDE}:{_SIDE}:flags=area,format=gray", "-fps_mode", "passthrough",
        "-c:v", "rawvideo", "-threads:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        cwd=path.parent, output_limit=cap, timeout=60)
    if len(decoded) != cap:
        raise AssertionError("No complete 450-frame bounded pixel trace.")
    return tuple(decoded[i:i + _PIXELS] for i in range(0, cap, _PIXELS))


def _delta(first, second):
    return max(abs(x - y) for x, y in zip(first, second, strict=True))


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native media toolchain")
class NativeVisualIntervalHostedTests(unittest.TestCase):
    def _observe(self, root, name, candidate, selected, assets):
        cwd = root / name
        cwd.mkdir()
        source_assets = {logical: assets.ingest(path, asset_id=logical, kind="video", metadata=probe_video(path),
                                                provenance="synthetic_offline")
                         for logical, path in zip(("shot_0", "shot_1"), selected, strict=True)}
        draft = _manifest()
        edit, measured = persist_measured_edit({
            "schema_version": REQUEST_SCHEMA, "duration": draft["duration_policy"],
            "video": [{"id": logical + "_placement", "start_frame": start, "end_frame": end,
                       "source_id": logical, "source_in_frame": 0, "repeat_of": None,
                       "transition": {"kind": "cut", "frames": 0}, "purpose": "Authored synthetic test source"}
                      for logical, start, end in (("shot_0", 0, _CUT), ("shot_1", _CUT, _FRAMES))],
            "audio": [{"id": "silent_placement", "kind": "silence", "source_id": None, "start_frame": 0,
                       "end_frame": _FRAMES, "repeat_of": None, "purpose": "Explicit synthetic silence"}],
            "caption_run_id": None,
            "sources": {logical: {"revision_id": asset.revision_id, "sha256": asset.sha256}
                        for logical, asset in source_assets.items()}}, asset_store=assets)
        reopened = reopen_measured_edit(edit.revision_id, measured.digest, asset_store=assets)
        recipe = plan_hard_cuts(reopened, revision_sizes={item.revision_id: item.size_bytes
                                                        for item in source_assets.values()})
        by_revision = {asset.revision_id: asset for asset in source_assets.values()}
        for slot in recipe.inputs:
            path = assets.path(by_revision[slot.revision_id], verify=True)
            shutil.copyfile(path, cwd / slot.name)
        reviewed = cwd / recipe.mux.output_name
        shutil.copyfile(candidate, reviewed)
        attempt = SimpleNamespace(recipe=recipe, cwd=cwd, runner=ToolRunner())
        seal, frames, end_ticks, audio_count, pcm = _inspect_candidate(attempt, reviewed, silent=True)
        self.assertEqual((frames, end_ticks, recipe.planned_audio_samples), (_FRAMES, _FRAMES * 512, _FRAMES * 1600))
        self.assertTrue(_FRAMES * 1600 <= audio_count <= _FRAMES * 1600 + 1024)
        self.assertEqual(seal.sha256, sha256_file(candidate))
        facts = _collect_retained_visual_boundaries(reopened, attempt, seal)
        self.assertEqual((facts.status, facts.missing_ticks, facts.unknown_ticks, facts.wrong_ticks),
                         ("classified", (), (), ()))
        self.assertEqual(tuple((mark.presentation_tick, mark.slot_ordinal) for mark in facts.samples),
                         ((0, 0), ((_CUT - 1) * 512, 0), (_CUT * 512, 1), ((_FRAMES - 1) * 512, 1)))
        pixels = _full_gray(reviewed, attempt.runner)
        self.assertEqual(seal.sha256, sha256_file(reviewed))
        return pixels, (audio_count, pcm.sha256), source_assets["shot_0"].sha256

    def test_same_clock_black_and_repeated_intervals_have_distinct_source_relative_facts(self):
        self.assertEqual(_OUT - _IN, 60)
        self.assertLess(0, _IN)
        self.assertLess(_OUT, _CUT - 1)
        self.assertFalse({_CUT // 3, 2 * _CUT // 3} & set(range(_IN, _OUT)))
        with TemporaryDirectory() as temp, patch("socket.socket", side_effect=AssertionError(
                "Visual interval characterization cannot use the network")) as network:
            root = Path(temp)
            assets = AssetStore(V3Store(Store(root / "workspace", allow_legacy_key=False),
                                        TrustedScope("visual_interval_fixture", "default")))
            first = _source(root, "moving-a.mp4", 4)
            second = _source(root, "moving-b.mp4", 1)
            baseline = _two_cut(root, "baseline.mp4", first, second, first)
            reference, clock, original = self._observe(root, "reference", baseline, (first, second), assets)
            self.assertTrue(all(max(frame) > 100 for frame in reference[_IN:_OUT]))
            self.assertGreater(max(_delta(reference[_IN - 1], frame) for frame in reference[_IN:_OUT]), 100)

            for kind in ("black", "freeze"):
                with self.subTest(kind=kind):
                    # Same final corruption against the moving source. The
                    # control authors the same interval before the final join,
                    # creating separate immutable source custody.
                    defective = _variant(root, f"defect-{kind}.mp4", baseline, kind)
                    authored = _variant(root, f"source-{kind}.mp4", first, kind)
                    matched = _two_cut(root, f"matched-{kind}.mp4", authored, second, first)
                    actual, actual_clock, defect_source = self._observe(
                        root, f"defect-{kind}", defective, (first, second), assets)
                    control, control_clock, intended_source = self._observe(
                        root, f"control-{kind}", matched, (authored, second), assets)

                    self.assertEqual((actual_clock, control_clock), (clock, clock))
                    self.assertEqual(defect_source, original)
                    self.assertNotEqual(intended_source, original)
                    self.assertEqual(intended_source, sha256_file(authored))
                    self.assertTrue(all(_delta(frame, reference[i]) <= 4 for i, frame in enumerate(actual)
                                        if not _IN <= i < _OUT))
                    self.assertTrue(all(_delta(frame, control[i]) <= 4 for i, frame in enumerate(actual)))
                    self.assertTrue(any(_delta(actual[i], reference[i]) > 100 for i in range(_IN, _OUT)))
                    authored_pixels = _full_gray(authored, ToolRunner())
                    self.assertTrue(all(_delta(frame, authored_pixels[i]) <= 4
                                        for i, frame in enumerate(control[_IN:_OUT], _IN)))
                    if kind == "black":
                        self.assertTrue(all(max(frame) <= 8 for frame in actual[_IN:_OUT]))
                    else:
                        self.assertTrue(all(_delta(frame, reference[_IN - 1]) <= 4 for frame in actual[_IN:_OUT]))
            network.assert_not_called()

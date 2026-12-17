"""Hosted exact private native dissolve, without activation or authorization."""
import hashlib
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.hard_cut_commands import PRIVATE_DISSOLVE_PROFILE, plan_hard_cuts, plan_private_dissolve
from cutline.v3.hard_cut_native_dissolve import rehearse_private_dissolve
from cutline.v3.measured_edit import REQUEST_SCHEMA, persist_measured_edit
from cutline.v3.media_probe import MediaError, ToolRunner, probe_audio, probe_video
from cutline.v3.store import V3Store


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media")
class PrivateDissolveHostedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.sources = {}
        for name, spec, color in (("opening", "size=160x240:rate=24", "0x202020"),
                                   ("closing", "size=360x640:rate=30", "0xd0d0d0")):
            path = root / (name + ".mp4")
            ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi",
                "-i", f"color=c={color}:{spec}:duration=8", "-an", "-vf",
                "drawbox=x=14:y=20:w=28:h=35:color=0x808080:t=fill:enable='lt(mod(t,1),0.5)'",
                "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                path.name], cwd=root, timeout=40)
            cls.sources[name] = path, probe_video(path)

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        self.store = V3Store(Store(self.root / "workspace", allow_legacy_key=False), TrustedScope("owner", "default"))
        self.assets = AssetStore(self.store)
        self.originals = {name: self.assets.ingest(path, asset_id=name, kind="video", metadata=meta,
                                                   provenance="synthetic_offline")
                          for name, (path, meta) in self.sources.items()}

    def _edit(self, *, overlap=10, with_voice=False):
        duration = 460 - overlap
        assets = dict(self.originals)
        audio = [{"id": "quiet", "source_id": None, "kind": "silence", "repeat_of": None,
                  "purpose": "Silent synthetic calibration", "start_frame": 0, "end_frame": duration}]
        if with_voice:
            path = self.root / "sample.wav"
            # Genuine, bounded nonzero PCM where the profile refuses speech.
            with wave.open(str(path), "wb") as pcm:
                pcm.setparams((1, 2, 16_000, 16_000, "NONE", "not compressed"))
                pcm.writeframes(b"\x00\x10\x00\xf0" * 8_000)
            assets["voice"] = self.assets.ingest(path, asset_id="voice", kind="audio", metadata=probe_audio(path),
                                                provenance="synthetic_offline")
            audio[0]["start_frame"] = 30
            audio.insert(0, {"id": "spoken", "source_id": "voice", "kind": "narration", "repeat_of": None,
                             "purpose": "Outside the no-cues silent profile", "start_frame": 0, "end_frame": 30})
        return persist_measured_edit({
            "schema_version": REQUEST_SCHEMA, "caption_run_id": None,
            "duration": {"minimum_frames": 450, "maximum_frames": None, "target_frames": None},
            "sources": {name: {"revision_id": asset.revision_id, "sha256": asset.sha256} for name, asset in assets.items()},
            "video": [{"id": "first", "source_id": "opening", "start_frame": 0, "end_frame": 230,
                       "source_in_frame": 0, "repeat_of": None, "purpose": "Retained first moving shot",
                       "transition": {"kind": "cut", "frames": 0}},
                      {"id": "second", "source_id": "closing", "start_frame": 230 - overlap, "end_frame": duration,
                       "source_in_frame": 0, "repeat_of": None, "purpose": "Retained second moving shot",
                       "transition": {"kind": "crossfade", "frames": overlap}}],
            "audio": audio}, asset_store=self.assets), {asset.revision_id: asset.size_bytes for asset in assets.values()}

    def test_native_blend_neighbors_exact_clocks_and_immutable_sources(self):
        (saved, edit), sizes = self._edit()
        recipe = plan_private_dissolve(edit, revision_sizes=sizes)
        self.assertEqual(recipe.profile, PRIVATE_DISSOLVE_PROFILE)
        self.assertEqual(recipe.sha256, plan_private_dissolve(edit, revision_sizes=sizes).sha256)
        self.assertEqual(tuple(s.expected_video_frames for s in recipe.normalize), (230, 230))
        self.assertEqual({(s.revision_id, s.sha256) for s in recipe.inputs},
                         {(x.revision_id, x.sha256) for x in self.originals.values()})
        result = rehearse_private_dissolve(saved.revision_id, edit_sha256=edit.digest,
            expected_recipe_sha256=recipe.sha256, asset_store=self.assets)
        self.assertEqual((result.profile, result.edit_sha256, result.recipe_sha256),
                         (PRIVATE_DISSOLVE_PROFILE, edit.digest, recipe.sha256))
        self.assertEqual(tuple(slot.frames for slot in result.normalized_slots), (230, 230))
        self.assertEqual((result.frames, result.exclusive_video_end_ticks, result.audio_program_samples),
                         (450, 450 * 512, 720_000))
        self.assertTrue(720_000 <= result.decoded_audio_samples <= 721_024)
        self.assertEqual(result.decoded_pcm_sha256,
                         hashlib.sha256(bytes(result.decoded_audio_samples * 4)).hexdigest())
        self.assertEqual(result.sampled_ticks, tuple(frame * 512 for frame in (219, 220, 225, 229, 230)))
        before, start, middle, last, after = result.mean_gray
        self.assertLessEqual(abs(before - start), 8)
        self.assertLess(start + 20, middle)
        self.assertLess(middle + 20, last)
        self.assertLessEqual(last, after + 8)
        self.assertTrue(result.vtt_bytes.startswith(b"WEBVTT\n"))
        self.assertNotIn(b"-->", result.vtt_bytes)
        self.assertEqual(result.vtt_sha256, hashlib.sha256(result.vtt_bytes).hexdigest())
        self.assertTrue(result.ffmpeg_version.startswith("ffmpeg version "))
        self.assertGreater(result.candidate.size_bytes, 0)
        self.assertEqual(len(result.candidate.sha256), 64)
        for asset in self.originals.values():
            self.assets.path(asset, verify=True)
        self._no_side_effects()

    def test_other_shapes_narration_hard_cut_and_missing_filter_hold(self):
        (_, wrong), sizes = self._edit(overlap=9)
        with self.assertRaises(MediaError) as unsupported:
            plan_private_dissolve(wrong, revision_sizes=sizes)
        self.assertEqual(unsupported.exception.code, "DISSOLVE_PROFILE")
        (_, narrated), sizes = self._edit(with_voice=True)
        with self.assertRaises(MediaError) as speech:
            plan_private_dissolve(narrated, revision_sizes=sizes)
        self.assertEqual(speech.exception.code, "DISSOLVE_PROFILE")
        (saved, edit), sizes = self._edit()
        with self.assertRaises(MediaError) as hard:
            plan_hard_cuts(edit, revision_sizes=sizes)
        self.assertEqual(hard.exception.code, "HARD_CUT_PROFILE")
        recipe = plan_private_dissolve(edit, revision_sizes=sizes)
        ran = []
        actual_run = ToolRunner.run

        def without_xfade(runner, tool, argv, **kwargs):
            if tool == "ffmpeg":
                self.assertTrue("-filters" in argv or "-encoders" in argv or "-version" in argv, argv)
                ran.append(tuple(argv))
            result = actual_run(runner, tool, argv, **kwargs)
            if tool == "ffmpeg" and "-filters" in argv:
                return b"\n".join(line for line in result.splitlines() if b"xfade" not in line.split())
            return result

        with patch.object(ToolRunner, "run", without_xfade), self.assertRaises(MediaError) as absent:
            rehearse_private_dissolve(saved.revision_id, edit_sha256=edit.digest,
                expected_recipe_sha256=recipe.sha256, asset_store=self.assets)
        self.assertEqual(absent.exception.code, "TOOL_CAPABILITY")
        self.assertTrue(any("-filters" in argv for argv in ran))
        self._no_side_effects()

    def _no_side_effects(self):
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(list(self.assets.private_directory("work").glob("hard-cut-normalize-*")), [])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        self.network.assert_not_called()

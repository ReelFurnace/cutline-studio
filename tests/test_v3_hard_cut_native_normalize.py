"""Hosted-only native proof of sealed synthetic normalization; no mux/worker."""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.hard_cut_commands import plan_hard_cuts
from cutline.v3.hard_cut_native_normalize import _open_normalized_attempt, rehearse_normalize_slot
from cutline.v3.measured_edit import REQUEST_SCHEMA, persist_measured_edit, reopen_measured_edit
from cutline.v3.media_probe import MediaError, ToolRunner, probe_video, sha256_file
from cutline.v3.store import V3Store
from test_v3_measured_edit import _audio, _pin, _track


@unittest.skipUnless(all(shutil.which(x) for x in ("ffmpeg", "ffprobe", "prlimit")), "requires native tools in hosted CI")
class HardCutNativeNormalizeHosted(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.motion = Path(temp.name) / "pattern.mp4"
        ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi",
            "-i", "testsrc2=size=160x240:rate=24:duration=15", "-an", "-c:v", "libx264",
            "-threads", "1", "-preset", "ultrafast", str(cls.motion)], cwd=cls.motion.parent)
        cls.meta = probe_video(cls.motion)

    def setUp(self):
        workspace = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workspace"
        self.store = V3Store(Store(workspace), TrustedScope("owner", "default"))
        self.assets = AssetStore(self.store)
        self.network = self.enterContext(patch("socket.socket", side_effect=AssertionError("No network in local rehearsal")))
        asset = self.assets.ingest(self.motion, asset_id="moving", kind="video", metadata=self.meta,
                                   provenance="synthetic_offline")
        self.source = self.assets.path(asset, verify=True)
        tracks = _track((125, 325))
        tracks[1]["source_in_frame"] = 3
        request = {"schema_version": REQUEST_SCHEMA, "duration": {"minimum_frames": 450, "maximum_frames": None,
                    "target_frames": None}, "video": tracks, "audio": [_audio("quiet", 0, 450)],
                    "sources": {"moving": _pin(asset)}, "caption_run_id": None}
        saved, compiled = persist_measured_edit(request, asset_store=self.assets)
        self.edit = reopen_measured_edit(saved.revision_id, compiled.digest, asset_store=self.assets)
        self.recipe = plan_hard_cuts(self.edit, revision_sizes={asset.revision_id: asset.size_bytes})
        self.work = self.assets.private_directory("work")

    def test_real_24fps_snapshot_normalizes_to_exact_decoded_30fps_slots(self):
        digest = sha256_file(self.source)
        with _open_normalized_attempt(self.edit, asset_store=self.assets,
                                      expected_recipe_sha256=self.recipe.sha256) as attempt:
            verified = attempt.slots
            self.assertEqual(len(list(attempt.cwd.glob("source_*.mp4"))), 1)
            for index, slot in enumerate(verified):
                self.assertEqual(sha256_file(attempt.cwd / f"normalized_{index:03d}.mp4"), slot.sealed.sha256)
            attempt.recheck_retained_bytes()

            # Exercise the recheck with a same-size substitution before mux.
            # Same-UID writers are outside the custody assumptions.
            changed = attempt.cwd / "normalized_001.mp4"
            data = changed.read_bytes()
            changed.chmod(0o600)
            changed.write_bytes(data[:-1] + bytes([data[-1] ^ 255]))
            with self.assertRaises(MediaError) as e:
                attempt.recheck_retained_bytes()
            self.assertEqual(e.exception.code, "NORMALIZED_SLOT_BYTES")
        self.assertEqual(tuple(e.frames for e in verified), (125, 325))
        self.assertEqual(tuple(e.first_pts for e in verified), (0, 0))
        self.assertEqual(tuple(e.final_pts for e in verified), (124 * 512, 324 * 512))
        self.assertEqual(tuple(e.exclusive_end for e in verified), (125 * 512, 325 * 512))
        self.assertEqual(tuple(e.time_base for e in verified), ((1, 15360),) * 2)
        for index, e in enumerate(verified):
            self.assertEqual((e.recipe_sha256, e.ordinal, e.sealed.alias),
                             (self.recipe.sha256, index, f"normalized_{index:03d}.mp4"))
            self.assertEqual(len(e.sealed.sha256), 64)
        self.assertEqual(sha256_file(self.source), digest)
        self.assertEqual(list(self.work.glob("hard-cut-normalize-*")), [])
        self.assertEqual(self.store.list_runs(), [])
        self.network.assert_not_called()

    def test_changed_same_size_retained_source_and_bad_recipe_never_normalize(self):
        with patch("cutline.v3.hard_cut_native_normalize.ToolRunner.run",
                   side_effect=AssertionError("Invalid source/recipe must stop before a tool runs")):
            with self.assertRaises(MediaError) as e:
                rehearse_normalize_slot(self.edit, asset_store=self.assets, expected_recipe_sha256="0" * 64, ordinal=0)
            self.assertEqual(e.exception.code, "NORMALIZE_RECIPE")
            with self.assertRaises(MediaError) as e:
                rehearse_normalize_slot(self.edit, asset_store=self.assets, expected_recipe_sha256=self.recipe.sha256,
                                        ordinal=0, cancelled=lambda: True)
            self.assertEqual(e.exception.code, "MEDIA_CANCELLED")
            raw = self.source.read_bytes()
            self.source.write_bytes(raw[:-1] + bytes([raw[-1] ^ 255]))
            with self.assertRaises(MediaError) as e:
                rehearse_normalize_slot(self.edit, asset_store=self.assets, expected_recipe_sha256=self.recipe.sha256, ordinal=0)
            self.assertEqual(e.exception.code, "NORMALIZE_SOURCE_HASH")
        self.assertEqual(list(self.work.glob("hard-cut-normalize-*")), [])
        self.assertEqual(self.store.list_runs(), [])
        self.network.assert_not_called()

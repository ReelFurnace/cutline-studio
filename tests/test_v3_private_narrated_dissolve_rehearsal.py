"""Hosted product-Worker proof parents and one actual native narrated dissolve."""
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import digest_json
from cutline.v3.hard_cut_commands import plan_private_dissolve
from cutline.v3.measured_edit import REQUEST_SCHEMA, persist_measured_edit
from cutline.v3.media_probe import MediaError, ToolRunner
from cutline.v3.private_claimed_export import reopen_private_claimed_export
from cutline.v3.private_dissolve_export import private_dissolve_handlers
from cutline.v3.private_dissolve_revision import compile_private_dissolve_execution
from cutline.v3.private_narrated_dissolve_rehearsal import PROFILE, open_verified_private_narrated_dissolve
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from test_v3_private_gain_admission import _SCOPE, _parent


def _contrast_clip(root, name, code, _native):
    # Exact existing marker-grid contract against complementary backgrounds.
    # A visible changing box provides motion without obscuring the marker.
    white = {0, 2, 3, 6 + code, *(11 + n for n in range(5) if n != code)}
    boxes = [f"drawbox=x={352 + (i % 4) * 4}:y={632 + (i // 4) * 4}:"
             f"w=4:h=4:color={'white' if i in white else 'black'}:t=fill" for i in range(16)]
    boxes.append("drawbox=x=80:y=360:w=110:h=110:color=0x808080:t=fill:enable='lt(mod(t,1),0.5)'")
    background = "0x202020" if code == 4 else "0xd0d0d0"
    ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-filter_threads", "1", "-f", "lavfi",
        "-i", f"color=c={background}:size=720x1280:rate=30:duration=8", "-an", "-vf", ",".join(boxes),
        "-c:v", "libx264", "-threads:v", "1", "-preset", "ultrafast", "-crf", "18", "-bf", "0",
        "-pix_fmt", "yuv420p", "-video_track_timescale", "15360", "-f", "mp4", name],
        cwd=root, timeout=60, file_limit=12 * 1024 * 1024)
    return root / name


def _attempt(store, run, kind):
    with store.tx(False) as cx:
        rows = cx.execute("SELECT a.id FROM v3_attempts a JOIN v3_nodes n ON n.run_id=a.run_id "
                          "AND n.node_id=a.node_id WHERE a.run_id=? AND n.kind=? AND a.state='completed' "
                          "AND a.transport='local' AND a.receipt IS NULL", (run, kind)).fetchall()
    return tuple(row[0] for row in rows)


def _snapshot(legacy):
    with legacy.tx(False) as cx:
        return tuple(cx.execute("SELECT count(*) FROM " + table).fetchone()[0]
                     for table in ("v3_runs", "v3_assets", "v3_attempts", "v3_events", "budget_records"))


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media tools")
class PrivateNarratedDissolveHostedTests(unittest.TestCase):
    def test_completed_private_workers_preserve_crossfade_narration_and_retained_cue(self):
        with TemporaryDirectory() as name, patch("socket.socket", side_effect=AssertionError("No network")) as network:
            root = Path(name)
            legacy = Store(root / "private", allow_legacy_key=False)
            speech_store = V3Store(legacy, _SCOPE, private_narrated_worker=True)
            with patch("test_v3_private_gain_admission._clip", side_effect=_contrast_clip):
                narration, narration_attempt, narration_receipt = _parent(root, speech_store)
            visual_store = V3Store(legacy, _SCOPE, initialize=False, private_dissolve_worker=True)
            assets = AssetStore(visual_store)
            speech_assets = speech_store.completed_assets(narration)
            inputs = {label: assets.get(speech_assets[label]) for label in ("shot_0", "shot_1")}
            video = [
                {"id": "first", "source_id": "shot_0", "start_frame": 0, "end_frame": 230,
                 "source_in_frame": 0, "repeat_of": None, "purpose": "Matched opening",
                 "transition": {"kind": "cut", "frames": 0}},
                {"id": "second", "source_id": "shot_1", "start_frame": 220, "end_frame": 450,
                 "source_in_frame": 0, "repeat_of": None, "purpose": "Matched closing",
                 "transition": {"kind": "crossfade", "frames": 10}},
            ]
            saved, edit = persist_measured_edit({
                "schema_version": REQUEST_SCHEMA, "caption_run_id": None,
                "duration": {"minimum_frames": 450, "maximum_frames": None, "target_frames": None},
                "sources": {name: {"revision_id": asset.revision_id, "sha256": asset.sha256}
                            for name, asset in inputs.items()},
                "video": video,
                "audio": [{"id": "quiet", "source_id": None, "kind": "silence", "repeat_of": None,
                           "purpose": "Retain proven transition video only", "start_frame": 0, "end_frame": 450}],
            }, asset_store=assets)
            recipe = plan_private_dissolve(edit, revision_sizes={a.revision_id: a.size_bytes for a in inputs.values()})
            graph = compile_private_dissolve_execution(saved.revision_id, edit_sha256=edit.digest,
                                                       expected_recipe_sha256=recipe.sha256, asset_store=assets)
            visual = visual_store.create(graph, request_id="retained-fixed-visual-dissolve")
            work = Worker(visual_store, handlers=private_dissolve_handlers())
            for _ in range(len(graph.nodes)):
                if "_render" in visual_store.completed_assets(visual):
                    break
                self.assertTrue(work.tick(visual))
            render, = _attempt(visual_store, visual, "render")
            self.assertEqual(_attempt(visual_store, visual, "verify"), ())
            common = {"visual_store": visual_store, "visual_run": visual, "narrated_store": speech_store,
                      "narrated_run": narration, "narrated_verify": narration_attempt}
            with self.assertRaises(Conflict), open_verified_private_narrated_dissolve(**common, visual_verify=render):
                self.fail("An actual completed Render alone is not verified dissolve authority.")
            self.assertTrue(work.tick(visual))
            verify, = _attempt(visual_store, visual, "verify")
            dissolve_receipt = reopen_private_claimed_export(visual_store, visual, verify)
            self.assertEqual(dissolve_receipt["technical_scope"], "fixed_synthetic_silent_native_dissolve")

            reopened = Store(legacy.root, allow_legacy_key=False, require_existing=True)
            common.update(visual_store=V3Store(reopened, _SCOPE, initialize=False, private_dissolve_worker=True),
                          narrated_store=V3Store(reopened, _SCOPE, initialize=False, private_narrated_worker=True),
                          visual_verify=verify)
            bad_scope = {**common, "narrated_store": visual_store}
            with self.assertRaises(Conflict), open_verified_private_narrated_dissolve(**bad_scope):
                self.fail("A different worker or workspace must never supply narration.")
            wrong_attempt = {**common, "narrated_verify": verify}
            with self.assertRaises(Conflict), open_verified_private_narrated_dissolve(**wrong_attempt):
                self.fail("A sibling Verify attempt under the same workspace is not narration authority.")
            with self.assertRaises(MediaError) as stopped, open_verified_private_narrated_dissolve(
                    **common, cancelled=lambda: True):
                self.fail("An initially cancelled proof must not run media tools.")
            self.assertEqual(stopped.exception.code, "MEDIA_CANCELLED")

            parent_vtt = AssetStore(speech_store).get(speech_assets["_captions"])
            expected_vtt = AssetStore(speech_store).path(parent_vtt, verify=True).read_bytes()
            before = _snapshot(legacy)
            with open_verified_private_narrated_dissolve(**common) as proven:
                self.assertEqual(proven.profile, PROFILE)
                self.assertEqual((proven.visual_receipt_sha256, proven.narration_receipt_sha256),
                                 (digest_json(dissolve_receipt), digest_json(narration_receipt)))
                self.assertEqual((proven.video_frames, proven.video_end_ticks, proven.audio_program_samples),
                                 (450, 450 * 512, 720_000))
                self.assertEqual(proven.decoded_pcm_sha256, narration_receipt["measurements"]["decoded_pcm_sha256"])
                self.assertNotEqual(proven.decoded_pcm_sha256, dissolve_receipt["measurements"]["decoded_pcm_sha256"])
                self.assertLess(Fraction(proven.crossing_cue_ms[0], 1000), Fraction(220, 30))
                self.assertGreater(Fraction(proven.crossing_cue_ms[1], 1000), Fraction(230, 30))
                self.assertEqual(proven.sidecar.read_bytes(), expected_vtt)
                self.assertEqual(sha256(proven.candidate.read_bytes()).hexdigest(), proven.candidate_seal.sha256)
                self.assertNotEqual(proven.candidate_seal.sha256, dissolve_receipt["assets"]["_render"]["sha256"])
                scratch = proven.candidate.parent
            self.assertFalse(scratch.exists())
            self.assertEqual(_snapshot(legacy), before)
            self.assertEqual(reopen_private_claimed_export(speech_store, narration, narration_attempt), narration_receipt)
            self.assertEqual(reopen_private_claimed_export(visual_store, visual, verify), dissolve_receipt)
            network.assert_not_called()

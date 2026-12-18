"""Hosted product-Worker proof parents and one actual native narrated dissolve."""
from contextlib import contextmanager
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
from cutline.v3.private_claimed_export import _load, reopen_private_claimed_export
from cutline.v3.private_dissolve_export import private_dissolve_handlers
from cutline.v3.private_dissolve_revision import compile_private_dissolve_execution
from cutline.v3.private_gain_vault import enroll_private_gain_vault
from cutline.v3.private_narrated_dissolve_execution import reopen_private_narrated_dissolve
from cutline.v3.private_narrated_dissolve_rehearsal import PROFILE, open_verified_private_narrated_dissolve
from cutline.v3.private_narrated_dissolve_revision import compile_private_narrated_dissolve
from cutline.v3.private_narrated_dissolve_worker import PrivateNarratedDissolveWorker
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from private_narrated_dissolve_readback_cases import exercise_narrated_dissolve_readback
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


@contextmanager
def _park_file(path):
    saved = path.with_name(path.name + ".test-retained")
    path.rename(saved)
    try:
        yield
    finally:
        saved.replace(path)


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
            with self.assertRaises(Conflict):
                V3Store(reopened, _SCOPE, initialize=False, private_narrated_dissolve_worker=True)
            enroll_private_gain_vault(reopened)
            child = V3Store(reopened, _SCOPE, initialize=False, private_narrated_dissolve_worker=True)
            parent_ids = dict(visual_run=visual, visual_verify=verify,
                              narrated_run=narration, narrated_verify=narration_attempt)
            with self.assertRaises(Conflict):
                compile_private_narrated_dissolve(store=child, **{**parent_ids, "visual_verify": render})
            compiled = compile_private_narrated_dissolve(store=child, **parent_ids)
            selected = child.create(compiled, request_id="durable-narrated-dissolve")
            self.assertEqual(child.create(compiled, request_id="durable-narrated-dissolve"), selected)
            ordinary = V3Store(reopened, _SCOPE, initialize=False)
            self.assertIsNone(ordinary.get_run(selected))
            self.assertIsNone(ordinary.claim_next(selected))
            self.assertFalse(Worker(child, handlers={}).tick(selected))
            self.assertEqual(child.get_run(selected)["attempt_count"], 0)
            new_work = PrivateNarratedDissolveWorker(child)
            self.assertTrue(new_work.tick(selected))  # Actual Captions.
            self.assertTrue(new_work.tick(selected))  # Actual Render.
            with self.assertRaises(Conflict):
                reopen_private_narrated_dissolve(child, selected)
            self.assertEqual(set(child.completed_assets(selected)), {"_captions", "_render"})
            verify_store = V3Store(Store(reopened.root, allow_legacy_key=False, require_existing=True), _SCOPE,
                                   initialize=False, private_narrated_dissolve_worker=True)
            self.assertTrue(PrivateNarratedDissolveWorker(verify_store).tick(selected))
            receipt = reopen_private_narrated_dissolve(verify_store, selected)
            selected_assets = AssetStore(verify_store)
            caption = selected_assets.get(receipt["caption"]["asset"]["revision_id"])
            self.assertEqual(selected_assets.path(caption, verify=True).read_bytes(), expected_vtt)
            self.assertNotEqual(caption.revision_id, parent_vtt.revision_id)
            candidates = {receipt["render_attempt_id"], receipt["attempt_id"], receipt["caption"]["attempt_id"]}
            self.assertEqual(len(candidates), 3)
            self.assertFalse(candidates & {render, verify, narration_attempt})
            self.assertEqual(receipt["measurements"]["decoded_pcm_sha256"],
                             narration_receipt["measurements"]["decoded_pcm_sha256"])
            self.assertEqual(receipt["technical_scope"], "fixed_synthetic_narrated_dissolve")
            self.assertFalse(receipt["publication_authorized"])
            restart = V3Store(Store(reopened.root, allow_legacy_key=False, require_existing=True), _SCOPE,
                              initialize=False, private_narrated_dissolve_worker=True)
            self.assertEqual(reopen_private_narrated_dissolve(restart, selected), receipt)
            self.assertIsNone(ordinary.get_run(selected))

            parent_assets = AssetStore(speech_store)
            retained_dependencies = {
                "timeline": narration_receipt["assets"]["_timeline"]["asset_revision_id"],
                "measured_edit": narration_receipt["edit_revision_id"],
            }
            for role, revision_id in retained_dependencies.items():
                with self.subTest(missing_original=role):
                    path = parent_assets.path(parent_assets.get(revision_id), verify=True)
                    with _park_file(path):
                        cold = V3Store(Store(reopened.root, allow_legacy_key=False, require_existing=True), _SCOPE,
                                       initialize=False, private_narrated_dissolve_worker=True)
                        with self.assertRaises((Conflict, MediaError)):
                            reopen_private_claimed_export(speech_store, narration, narration_attempt)
                        with self.assertRaises((Conflict, MediaError)):
                            reopen_private_narrated_dissolve(cold, selected)
                    self.assertEqual(reopen_private_narrated_dissolve(cold, selected), receipt)

            # Reuse one genuine independent decoder run for two terminal
            # writer adverses. Both failed writes must leave Verify uncommitted.
            affected = restart.create(compiled, request_id="durable-narrated-dissolve-late-custody")
            fault_worker = PrivateNarratedDissolveWorker(restart)
            self.assertTrue(fault_worker.tick(affected))
            self.assertTrue(fault_worker.tick(affected))
            voice_id = narration_receipt["narration_handoff"]["narration"]["asset_revision_id"]
            voice_path = parent_assets.path(parent_assets.get(voice_id), verify=True)
            media = fault_worker.assets.get(restart.completed_assets(affected)["_render"])
            media_path = fault_worker.assets.path(media, verify=True)
            self.assertLess(media.size_bytes, 12 * 1024 * 1024)
            complete = fault_worker._complete
            rejected = []

            def break_terminal_closure(context, verification_id):
                self.assertEqual(context.node.kind, "verify")
                self.assertEqual(fault_worker.assets.get(verification_id).kind, "json")
                with _park_file(voice_path):
                    # Prove the original exact parent and the attempted child
                    # both reject the same disappearance after real decode.
                    with self.assertRaises((Conflict, MediaError)):
                        reopen_private_claimed_export(speech_store, narration, narration_attempt)
                    with self.assertRaises((Conflict, MediaError)):
                        complete(context, verification_id)
                    rejected.append("missing original narration")
                self.assertEqual(reopen_private_claimed_export(speech_store, narration, narration_attempt),
                                 narration_receipt)
                with restart.tx(False) as cx:
                    self.assertIsNone(_load(cx, context.claim.attempt_id))
                with _park_file(media_path):
                    media_path.write_bytes(bytes(media.size_bytes))  # New inode, same length.
                    with self.assertRaises((Conflict, MediaError)):
                        complete(context, verification_id)
                    rejected.append("replaced committed child MP4")
                with restart.tx(False) as cx:
                    self.assertIsNone(_load(cx, context.claim.attempt_id))
                rejected.append("no receipt from either terminal rollback")
                raise Conflict("Controlled test stop after both rejected terminal writes.")

            with patch.object(fault_worker, "_complete", side_effect=break_terminal_closure) as guarded:
                self.assertTrue(fault_worker.tick(affected))
            guarded.assert_called_once()
            self.assertEqual(rejected, ["missing original narration", "replaced committed child MP4",
                                        "no receipt from either terminal rollback"])
            self.assertEqual(_attempt(restart, affected, "verify"), ())
            with self.assertRaises(Conflict):
                reopen_private_narrated_dissolve(restart, affected)
            self.assertEqual(reopen_private_narrated_dissolve(restart, selected), receipt)

            # A real additional Render and independent decode/review of its
            # actual MP4 cannot finish if cancellation wins at the writer.
            cancelled_run = restart.create(compiled, request_id="durable-narrated-dissolve-cancel")
            cancelled_worker = PrivateNarratedDissolveWorker(restart)
            self.assertTrue(cancelled_worker.tick(cancelled_run))
            self.assertTrue(cancelled_worker.tick(cancelled_run))
            real_complete = cancelled_worker._complete

            def cancel_before_completion(context, asset_revision_id):
                self.assertEqual(context.node.kind, "verify")
                restart.cancel(cancelled_run)
                return real_complete(context, asset_revision_id)

            with patch.object(cancelled_worker, "_complete", side_effect=cancel_before_completion) as at_writer:
                self.assertTrue(cancelled_worker.tick(cancelled_run))
            at_writer.assert_called_once()
            with self.assertRaises(Conflict):
                reopen_private_narrated_dissolve(restart, cancelled_run)
            self.assertEqual(_attempt(restart, cancelled_run, "verify"), ())
            self.assertEqual(restart.get_run(cancelled_run)["state"], "cancelled")
            self.assertEqual(reopen_private_narrated_dissolve(restart, selected), receipt)
            self.assertEqual(reopen_private_claimed_export(speech_store, narration, narration_attempt), narration_receipt)
            self.assertEqual(reopen_private_claimed_export(visual_store, visual, verify), dissolve_receipt)
            exercise_narrated_dissolve_readback(self, root, restart, selected, affected, receipt)
            self.assertEqual(_snapshot(legacy)[-1], before[-1])
            network.assert_not_called()

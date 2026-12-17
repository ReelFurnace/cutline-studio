"""Hosted private success binds a real Render and Verify claim to exact native media."""
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from cutline.db import Conflict, Store
from cutline.v3.api import API_VERSION, APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical, digest_json
from cutline.v3.hard_cut_native_mux import _claimed_spool_preflight
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, probe_video
from cutline.v3.motion_preview import MotionPreviewAPI
from cutline.v3.private_claimed_export import (
    _load, private_claimed_export_handlers, reopen_private_claimed_export,
)
from cutline.v3.private_claimed_revision import compile_private_claimed_export
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers
from cutline.v3.review_service import ReviewError, ReviewService
from cutline.v3.speech_execution import compile_pinned_speech
from cutline.v3.store import UnsupportedSavedRevision, V3Store
from cutline.v3.worker import Worker
from tools.v3_render_fixture import fixture_manifest


class ClaimedSpoolStorageTests(unittest.TestCase):
    def test_cumulative_ceiling_and_real_copy_free_space_are_separate_guards(self):
        limits = replace(DEFAULT_LIMITS, max_temporary_bytes=1000)
        recipe = SimpleNamespace(mux=SimpleNamespace(file_limit_bytes=200),
                                 total_scratch_bytes=750, media_limits=limits)
        work = Path("worker-spool")
        with patch("cutline.v3.hard_cut_native_mux.disk_preflight") as preflight:
            _claimed_spool_preflight(recipe, work)
            preflight.assert_called_once_with(work, required_bytes=950, limits=limits)
            preflight.reset_mock()
            recipe.total_scratch_bytes = 801
            with self.assertRaisesRegex(MediaError, "cumulative scratch envelope"):
                _claimed_spool_preflight(recipe, work)
            preflight.assert_not_called()
            with self.assertRaisesRegex(MediaError, "sealed candidate size"):
                _claimed_spool_preflight(recipe, work, candidate_bytes=201)
            preflight.assert_not_called()
            preflight.side_effect = MediaError("MEDIA_DISK", "Insufficient test disk.")
            with self.assertRaisesRegex(MediaError, "Insufficient test disk"):
                _claimed_spool_preflight(recipe, work, candidate_bytes=137)
            preflight.assert_called_once_with(work, required_bytes=274, limits=limits)


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "claimed private export needs hosted native media")
class PrivateClaimedExportHostedTests(unittest.TestCase):
    def test_two_real_producers_and_verify_restart_never_release_a_public_export(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        legacy = Store(root / "workspace", allow_legacy_key=False)
        scope = TrustedScope("owner", "default")
        store = V3Store(legacy, scope, private_claimed_worker=True)
        default = V3Store(legacy, scope)
        assets = AssetStore(store)
        manifest = fixture_manifest(2)
        sources = {}
        for name, code, seconds in (("shot_0", 4, 9), ("shot_1", 1, 15)):
            path = root / f"{name}.mp4"
            bright = {0, 2, 3, 6 + code, *(11 + n for n in range(5) if n != code)}
            filters = [f"drawbox=x={352 + (i % 4) * 4}:y={632 + (i // 4) * 4}:"
                       f"w=4:h=4:color={'white' if i in bright else 'black'}:t=fill" for i in range(16)]
            filters.insert(0, "drawbox=x=80:y=360:w=110:h=110:color=white:t=fill:enable='lt(mod(t,1),0.5)'")
            ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                f"color=c=gray:size=720x1280:rate=30:duration={seconds}", "-an", "-vf", ",".join(filters),
                "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-crf", "18", "-bf", "0",
                "-pix_fmt", "yuv420p", "-video_track_timescale", "15360", path.name], cwd=root)
            source = assets.ingest(path, asset_id=name, kind="video", metadata=probe_video(path),
                                   provenance="synthetic_offline")
            sources[name] = source.revision_id
        compilation = compile_private_claimed_export(canonical(manifest), capabilities=offline_profiles(),
                                                     scope=scope, asset_bindings=sources)
        self.assertTrue(compilation.valid, compilation.issues)
        with self.assertRaises(Conflict):
            default.create(compilation.revision, request_id="default-no-private-admission")
        run = store.create(compilation.revision, request_id="private-actual-native-claim")
        abandoned = store.create(compilation.revision, request_id="private-abandoned-native-claim")
        self.assertEqual(default.list_runs(), [])
        self.assertIsNone(default.get_run(run))
        self.assertFalse(Worker(default, handlers=offline_handlers()).tick(run))
        with self.assertRaises(UnsupportedSavedRevision):
            default.load_revision(run)
        with self.assertRaises(Conflict):
            default.cancel(run)

        stale = store.claim_next(abandoned)
        self.assertIsNotNone(stale)

        def persisted(run_id):
            with store.tx(False) as cx:
                return tuple(tuple(row) for table, key in (("v3_runs", "id"), ("v3_nodes", "run_id"),
                    ("v3_attempts", "run_id"), ("v3_events", "run_id"))
                    for row in cx.execute(f"SELECT * FROM {table} WHERE {key}=? ORDER BY rowid", (run_id,)))

        before = persisted(abandoned)
        self.assertFalse(Worker(default, handlers=offline_handlers()).tick(abandoned))
        self.assertEqual(persisted(abandoned), before)
        self.assertFalse(Worker(store, handlers=private_claimed_export_handlers()).tick(abandoned))
        self.assertIn("PRIVATE_NATIVE_INTERRUPTED", store.get_run(abandoned)["public_error"])
        with self.assertRaises(Conflict):
            store.fail(stale)
        held = persisted(abandoned)
        for current in (default, store):
            with self.assertRaises(Conflict):
                current.resume(abandoned)
        self.assertEqual(persisted(abandoned), held)

        ordinary = compile_pinned_speech(canonical(manifest), capabilities=offline_profiles(), scope=scope,
                                         asset_bindings=sources, caption_evidence=True)
        old_run = default.create(ordinary.revision, request_id="ordinary-caption-control")
        self.assertEqual([row["id"] for row in default.list_runs()], [old_run])
        self.assertIsNone(store.claim_next(old_run))
        old_claim = default.claim_next(old_run)
        self.assertIsNotNone(old_claim)
        default.fail(old_claim)
        ticket = Mock()

        @contextmanager
        def admit(key, digest, *, new_run, run_id):
            self.assertEqual((key, digest, new_run, run_id),
                             ("resume_" + old_run, ordinary.revision.digest, False, old_run))
            yield ticket

        motion = MotionPreviewAPI(legacy, scope, enabled=True, admission=admit)
        status, state = motion.post(f"/api/v3/runs/{old_run}/resume", {"api_version": API_VERSION})
        self.assertEqual((status, state["state"]), (200, "queued"))
        ticket.confirm.assert_called_once_with(run_id=old_run, active=True)
        with self.assertRaises(APIError) as motion_private:
            motion.post(f"/api/v3/runs/{abandoned}/resume", {"api_version": API_VERSION})
        self.assertEqual(motion_private.exception.code, "RUN_UNAVAILABLE")
        self.assertEqual(ReviewService(default).history(old_run)["sessions"], [])
        with self.assertRaises(ReviewError) as no_review:
            ReviewService(default).history(abandoned)
        self.assertEqual(no_review.exception.code, "REVIEW_UNAVAILABLE")
        verify_ids = []

        def worker(current):
            handlers = private_claimed_export_handlers()
            original = handlers["verify"]

            def verify(context, destination):
                attempt = context.claim.attempt_id
                verify_ids.append(attempt)
                result = original(context, destination)
                # Staged evidence inside actual Verify is not success until
                # ordinary Worker ingest and exact same-claim completion.
                self.assertIsNone(reopen_private_claimed_export(current, run, attempt))
                return result

            handlers["verify"] = verify
            return Worker(current, handlers=handlers)

        worker(store).run_until_idle(run)
        view = store.get_run(run)
        self.assertEqual(view["state"], "review", view["public_error"])
        self.assertEqual([row["id"] for row in default.list_runs()], [old_run])
        self.assertEqual(len(verify_ids), 1)
        first = verify_ids[0]
        restarted = V3Store(Store(legacy.root, allow_legacy_key=False, require_existing=True), scope,
                            initialize=False, private_claimed_worker=True)
        receipt = reopen_private_claimed_export(restarted, run, first)
        self.assertEqual((receipt["status"], receipt["verify_attempt_id"]), ("private_verified", first))
        self.assertTrue(receipt["native_same_attempt_verified"])
        self.assertFalse(receipt["production_qualified"])
        self.assertFalse(receipt["provider_dispatch_authorized"])
        self.assertFalse(receipt["publication_authorized"])
        render = receipt["assets"]["_render"]
        vtt = receipt["assets"]["_captions"]
        self.assertEqual(render["asset_revision_id"], restarted.artifact_for_run(run, "_render"))
        self.assertEqual(vtt["asset_revision_id"], restarted.artifact_for_run(run, "_captions"))
        self.assertEqual(len({first, render["producer_attempt_id"], vtt["producer_attempt_id"]}), 3)
        verified = restarted.artifact_for_run(run, "_verification")
        self.assertIsNotNone(verified)
        with restarted.tx(False, share_reads=True) as cx:
            staged = _load(cx, render["producer_attempt_id"])
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        self.assertEqual(digest_json(staged), receipt["render_receipt_sha256"])
        self.assertEqual(staged["candidate_sha256"], render["sha256"])
        self.assertEqual(staged["vtt_sha256"], vtt["sha256"])
        self.assertEqual((staged["video_frames"], staged["video_end_ticks"], staged["waveform"]),
                         (720, 368640, "declared_silence_verified"))
        self.assertEqual(staged["cut_markers"], [[0, 0], [137728, 0], [138240, 1], [368128, 1]])

        api = V3API(legacy, scope, enabled=True)
        with self.assertRaises(APIError) as not_public:
            api.artifact(run, render["asset_revision_id"])
        self.assertEqual(not_public.exception.code, "RUN_UNAVAILABLE")
        with self.assertRaises(Conflict):
            reopen_private_claimed_export(default, run, first)
        self.assertIsNone(reopen_private_claimed_export(restarted, abandoned, stale.attempt_id))
        self.assertIsNone(reopen_private_claimed_export(restarted, run, str(uuid4())))
        with self.assertRaises(Conflict):
            reopen_private_claimed_export(restarted, str(uuid4()), first)

        retained = AssetStore(restarted)
        for asset_id in (render["asset_revision_id"], vtt["asset_revision_id"], receipt["edit_revision_id"], verified):
            path = retained.path(retained.get(asset_id), verify=True)
            original = path.read_bytes()
            try:
                path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                with self.assertRaises(Conflict):
                    reopen_private_claimed_export(restarted, run, first)
            finally:
                path.write_bytes(original)
        self.assertEqual(reopen_private_claimed_export(restarted, run, first), receipt)

        # A real new private run, not a reused success. Cancel after the
        # active Verify has staged its canonical evidence but before its
        # ordinary ingestion/completion reaches the SQLite writer.
        cancelled = restarted.create(compilation.revision, request_id="cancel-private-at-completion")
        cancel_handlers = private_claimed_export_handlers()
        native_verify = cancel_handlers["verify"]
        cancelled_ids = []

        def cancel_at_completion(context, destination):
            result = native_verify(context, destination)
            attempt_id = context.claim.attempt_id
            cancelled_ids.append(attempt_id)
            with restarted.tx(False) as cx:
                self.assertEqual(_load(cx, attempt_id)["stage"], "verified_pair")
            restarted.cancel(cancelled)
            return result

        cancel_handlers["verify"] = cancel_at_completion
        Worker(restarted, handlers=cancel_handlers).run_until_idle(cancelled)
        self.assertEqual(len(cancelled_ids), 1)
        self.assertEqual(restarted.get_run(cancelled)["state"], "cancelled")
        self.assertIsNone(restarted.artifact_for_run(cancelled, "_verification"))
        self.assertIsNone(reopen_private_claimed_export(restarted, cancelled, cancelled_ids[0]))
        self.assertEqual(reopen_private_claimed_export(restarted, run, first), receipt)
        from private_native_readback_cases import exercise_private_readback
        exercise_private_readback(self, root / "readback-app", legacy, receipt, profile="silent",
                                  held_verify=(cancelled, cancelled_ids[0]))
        network.assert_not_called()

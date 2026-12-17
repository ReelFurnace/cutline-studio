"""Hosted exact private native dissolve, without activation or authorization."""
import hashlib
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave
from uuid import uuid4

from cutline.db import Conflict, Store
from cutline.v3.api import APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, digest_json
from cutline.v3.hard_cut_commands import PRIVATE_DISSOLVE_PROFILE, plan_hard_cuts, plan_private_dissolve
from cutline.v3.hard_cut_native_dissolve import rehearse_private_dissolve
from cutline.v3.measured_edit import REQUEST_SCHEMA, persist_measured_edit
from cutline.v3.media_probe import MediaError, ToolRunner, probe_audio, probe_video, sha256_file
from cutline.v3.private_claimed_export import _load, reopen_private_claimed_export
from cutline.v3.private_dissolve_export import private_dissolve_handlers
from cutline.v3.private_dissolve_revision import (DISSOLVE_COMPILER, PrivateDissolveRevision, _graph,
                                                  compile_private_dissolve_execution)
from cutline.v3.speech_execution import read_supported_revision
from cutline.v3.store import UnsupportedSavedRevision, V3Store
from cutline.v3.worker import Worker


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

    def test_saved_private_dissolve_can_bind_only_fixed_inputs_and_is_opaque_to_other_workers(self):
        (stored_edit, edit), sizes = self._edit()
        recipe = plan_private_dissolve(edit, revision_sizes=sizes)
        with self.assertRaises(Conflict):
            compile_private_dissolve_execution(stored_edit.revision_id, edit_sha256=edit.digest,
                                               expected_recipe_sha256=recipe.sha256, asset_store=self.assets)
        with self.assertRaises(Conflict):
            V3Store(self.store.legacy, self.store.scope, private_claimed_worker=True, private_dissolve_worker=True)
        isolated = V3Store(self.store.legacy, self.store.scope, private_dissolve_worker=True)
        compatible = AssetStore(isolated)
        revision = compile_private_dissolve_execution(stored_edit.revision_id, edit_sha256=edit.digest,
                                                       expected_recipe_sha256=recipe.sha256, asset_store=compatible)
        self.assertEqual(revision.compiler_version, DISSOLVE_COMPILER)
        self.assertEqual(revision.manifest["source_placements"], [[0, 230], [220, 450]])
        self.assertEqual(revision.manifest["overlap_frames"], 10)
        self.assertEqual(PrivateDissolveRevision.from_dict(revision.to_dict()), revision)
        with self.assertRaises(ValueError):
            read_supported_revision(revision.to_dict())
        invalid = revision.to_dict()
        invalid["manifest"]["overlap_frames"] = 9
        excluded = {"revision_id", "digest", "provider_dispatch_authorized", "production_qualified"}
        invalid["digest"] = digest_json({key: value for key, value in invalid.items() if key not in excluded})
        invalid["revision_id"] = "execution_" + invalid["digest"]
        with self.assertRaises(ValueError):
            PrivateDissolveRevision.from_dict(invalid)
        with self.assertRaises(Conflict):
            self.store.create(revision, request_id="deny-dissolve-for-default")
        # A candidate with a coherent outer hash and plausible alternate
        # descriptor cannot make a new run without actual recipe rebinding.
        for name in ("recipe", "swapped_sources"):
            forged = revision.to_dict()
            if name == "recipe":
                forged["manifest"]["recipe_sha256"] = ("a" if recipe.sha256[0] != "a" else "b") * 64
            else:
                forged["manifest"]["sources"].reverse()
            forged["nodes"] = [node.to_dict() for node in _graph(forged["manifest"])]
            forged["digest"] = digest_json({key: v for key, v in forged.items() if key not in excluded})
            forged["revision_id"] = "execution_" + forged["digest"]
            claimed = PrivateDissolveRevision.from_dict(forged)
            with self.subTest(candidate=name):
                with self.assertRaises(Conflict) as refused:
                    isolated.create(claimed, request_id="deny-" + name)
                self.assertIn("dissolve", str(refused.exception))
                self.assertIsNone(isolated.lookup_request("deny-" + name))
        self.assertEqual(isolated.list_runs(), [])
        run = isolated.create(revision, request_id="durable-dissolve-inputs")
        self.assertEqual(isolated.create(revision, request_id="durable-dissolve-inputs"), run)
        self.assertIsNone(self.store.lookup_request("durable-dissolve-inputs"))
        self.assertIsNone(self.store.get_run(run))
        self.assertFalse(Worker(self.store, handlers={}).tick(run))
        with self.assertRaises(UnsupportedSavedRevision):
            self.store.load_revision(run)
        with self.assertRaises(APIError) as hidden:
            V3API(self.store.legacy, self.store.scope, enabled=True).run(run)
        self.assertEqual(hidden.exception.code, "RUN_UNAVAILABLE")
        self.assertEqual(self.store.list_runs(), [])
        worker = Worker(isolated, handlers={})  # only immutable bound inputs can be handled in this slice
        for _ in range(3):
            self.assertTrue(worker.tick(run))
        bound = {"_measured_edit": stored_edit.revision_id, "left": self.originals["opening"].revision_id,
                 "right": self.originals["closing"].revision_id}
        self.assertEqual(isolated.completed_assets(run), bound)
        stale = isolated.claim_next(run)
        self.assertEqual(stale.node_id, "timeline:dissolve")
        self.assertFalse(Worker(self.store, handlers={}).tick(run))
        self.assertEqual(isolated.get_run(run)["state"], "running")
        reopened = V3Store(Store(self.store.root, allow_legacy_key=False, require_existing=True),
                           self.store.scope, initialize=False, private_dissolve_worker=True)
        self.assertEqual(reopened.load_revision(run), revision)
        self.assertFalse(Worker(reopened, handlers={}).tick(run))
        self.assertEqual(reopened.get_run(run)["state"], "hold")
        self.assertIn("PRIVATE_NATIVE_INTERRUPTED", reopened.get_run(run)["public_error"])
        self.assertEqual(reopened.completed_assets(run), bound)
        self.assertIsNone(reopened.artifact_for_run(run, "_render"))
        self.assertIsNone(reopened.artifact_for_run(run, "_verification"))
        with self.assertRaises(Conflict):
            reopened.resume(run)
        with self.assertRaises(Conflict):
            reopened.fail(stale)
        with reopened.tx(False) as cx:
            self.assertEqual([tuple(row) for row in cx.execute("SELECT id,state,transport FROM v3_attempts "
                "WHERE run_id=? AND node_id=?", (run, stale.node_id))], [(stale.attempt_id, "interrupted", "local")])
        self._no_side_effects()

    def test_real_private_worker_retains_verified_dissolve_across_reopen(self):
        (stored_edit, edit), sizes = self._edit()
        recipe = plan_private_dissolve(edit, revision_sizes=sizes)
        store = V3Store(self.store.legacy, self.store.scope, private_dissolve_worker=True)
        revision = compile_private_dissolve_execution(stored_edit.revision_id, edit_sha256=edit.digest,
                                                       expected_recipe_sha256=recipe.sha256,
                                                       asset_store=AssetStore(store))

        def reopen():
            return V3Store(Store(store.root, allow_legacy_key=False, require_existing=True),
                           store.scope, initialize=False, private_dissolve_worker=True)

        def render_before_verify(run):
            worker = Worker(store, handlers=private_dissolve_handlers())
            render_native = worker.handlers["render"]
            seen = []

            def render(context, destination):
                result = render_native(context, destination)
                attempt = context.claim.attempt_id
                seen.append(attempt)
                with store.tx(False) as cx:
                    staged = _load(cx, attempt)
                self.assertEqual(staged["stage"], "dissolve_pair")
                self.assertEqual(sha256_file(destination), staged["candidate_sha256"])
                self.assertIsNone(reopen_private_claimed_export(store, run, attempt))
                return result

            worker.handlers["render"] = render
            for _ in range(12):
                if store.artifact_for_run(run, "_render") is not None:
                    break
                self.assertTrue(worker.tick(run))
            completed = store.artifact_for_run(run, "_render")
            self.assertIsNotNone(completed, store.get_run(run)["public_error"])
            self.assertEqual(len(seen), 1)
            self.assertIsNone(store.artifact_for_run(run, "_verification"))
            return completed, seen[0]

        def finish_verify(run, *, cancel=False):
            restarted = reopen()
            worker = Worker(restarted, handlers=private_dissolve_handlers())
            verify_native, attempts = worker.handlers["verify"], []

            def verify(context, destination):
                result = verify_native(context, destination)
                attempt = context.claim.attempt_id
                attempts.append(attempt)
                with restarted.tx(False) as cx:
                    staged = _load(cx, attempt)
                self.assertEqual(staged["stage"], "verified_pair")
                self.assertIsNone(reopen_private_claimed_export(restarted, run, attempt))
                if cancel:
                    restarted.cancel(run)
                return result

            worker.handlers["verify"] = verify
            worker.run_until_idle(run)
            state = restarted.get_run(run)
            self.assertEqual(state["state"], "cancelled" if cancel else "review", state["public_error"])
            self.assertEqual(len(attempts), 1)
            return attempts[0]

        run = store.create(revision, request_id="real-private-dissolve-render")
        candidate, render_attempt = render_before_verify(run)
        self.assertFalse(Worker(self.store, handlers={}).tick(run))
        self.assertIsNone(self.store.get_run(run))
        self.assertIsNone(reopen_private_claimed_export(reopen(), run, render_attempt))
        attempt = finish_verify(run)
        retained = reopen()
        receipt = reopen_private_claimed_export(retained, run, attempt)
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["technical_scope"], "fixed_synthetic_silent_native_dissolve")
        self.assertEqual(receipt["technical_verdict"], "pass")
        self.assertEqual(receipt["creative_verdict"], "not_assessed")
        self.assertFalse(receipt["publication_authorized"])
        self.assertEqual(receipt["edit_revision_id"], stored_edit.revision_id)
        self.assertEqual(receipt["edit_sha256"], edit.digest)
        self.assertEqual(receipt["render_recipe_sha256"], recipe.sha256)
        self.assertEqual(receipt["assets"]["_render"]["asset_revision_id"], candidate)
        self.assertEqual(receipt["assets"]["_render"]["producer_attempt_id"], render_attempt)
        self.assertNotEqual(attempt, render_attempt)
        self.assertEqual(receipt["measurements"]["video_frames"], 450)
        self.assertEqual(receipt["measurements"]["video_end_ticks"], 230_400)
        self.assertEqual(receipt["measurements"]["caption_clock"],
                         {"coverage": "not_applicable", "cue_count": 0, "last_cue_end_ms": 0})
        for name in ("_render", "_timeline", "_captions"):
            art = receipt["assets"][name]
            assets = AssetStore(retained)
            path = assets.path(assets.get(art["asset_revision_id"]), verify=True)
            self.assertEqual(sha256_file(path), art["sha256"])
        source_file = self.assets.path(self.originals["opening"], verify=True)
        original = source_file.read_bytes()
        try:
            source_file.write_bytes(bytes([original[0] ^ 1]) + original[1:])
            with self.assertRaises(Conflict):
                reopen_private_claimed_export(retained, run, attempt)
        finally:
            source_file.write_bytes(original)
        self.assertEqual(reopen_private_claimed_export(retained, run, attempt), receipt)

        cancelled = store.create(revision, request_id="cancel-staged-private-dissolve-verify")
        render_before_verify(cancelled)
        cancelled_attempt = finish_verify(cancelled, cancel=True)
        self.assertIsNone(reopen_private_claimed_export(reopen(), cancelled, cancelled_attempt))
        self.assertIsNone(reopen().artifact_for_run(cancelled, "_verification"))
        with self.assertRaises(Conflict):
            reopen_private_claimed_export(reopen(), cancelled, attempt)
        with self.assertRaises(APIError) as hidden:
            V3API(self.store.legacy, self.store.scope, enabled=True).artifact(run, candidate)
        self.assertEqual(hidden.exception.code, "RUN_UNAVAILABLE")
        self.assertEqual(reopen_private_claimed_export(reopen(), run, attempt), receipt)
        # One exact complete receipt may be served from the quiescent vault.
        # A stage-1 admission and even its real stage-2 Render proof must not.
        admitted = store.create(revision, request_id="not-yet-rendered-private-dissolve")
        exact_media = {}
        assets = AssetStore(retained)
        for kind, name in (("mp4", "_render"), ("vtt", "_captions")):
            pinned = assets.get(receipt["assets"][name]["asset_revision_id"])
            exact_media[kind] = assets.path(pinned, verify=True).read_bytes()
        self.assertIn(b"Intentionally silent; captions do not apply.", exact_media["vtt"])
        self.assertNotIn(b"-->", exact_media["vtt"])
        self._no_side_effects()
        from private_native_readback_cases import exercise_private_readback

        exercise_private_readback(self, self.root / "dissolve-review-app", store.legacy, receipt,
            profile="dissolve", exact_media=exact_media, held_verify=(cancelled, cancelled_attempt),
            unready_attempts=((admitted, str(uuid4())), (run, render_attempt)))

    def _no_side_effects(self):
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(list(self.assets.private_directory("work").glob("hard-cut-normalize-*")), [])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        self.network.assert_not_called()

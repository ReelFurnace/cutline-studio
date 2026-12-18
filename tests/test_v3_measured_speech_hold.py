"""Visible, strictly scoped #82 window holds via the real local graph worker."""
import base64
from dataclasses import replace
from pathlib import Path
import json
import os
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.server import Studio
from cutline.v3.api import APIError, API_VERSION, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.caption_hold import PinnedSpeechWindowMismatch, SpeechWindowEvidence
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.media_probe import probe_video
from cutline.v3.motion_preview import MotionPreviewAPI
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers
from cutline.v3.speech import CAPTION_COMPILER_VERSION
from cutline.v3.speech_execution import compile_pinned_speech
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_measured_timing_fixture import decisions
import test_v3_pinned_caption_alignment as fixture


_SHORT = "SPEECH_WINDOW_SHORT"
_EXCESS = "SPEECH_WINDOW_EXTRA_SILENCE"
_PRIVATE = "untrusted /home/secret path, supplied transcript and credential"
_GENERIC = "A local node stopped. Saved inputs were kept; review the issue before resuming."


class MeasuredSpeechHoldTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = Store(self.root / "workspace")
        self.scope = TrustedScope("owner", "default")
        self.store = V3Store(self.workspace, self.scope)
        self.assets = AssetStore(self.store)
        self.network = self.enterContext(patch("socket.socket", side_effect=AssertionError("No network in fixture.")))
        self.take = self.enterContext(patch("cutline.v3.speech_media._fixture_take", side_effect=fixture.fake_take(39600)))
        for target in ("disk_preflight", "preflight_tools"):
            self.enterContext(patch("cutline.v3.speech_media." + target))
        self.enterContext(patch("cutline.v3.timeline.probe_video", side_effect=fixture.fake_motion_read))

    def prepare(self, request, *, frames=74, opt_in=True, real_motion=False):
        audio = (fixture.CASE[0], (*fixture.CASE[1][:3], frames), (*fixture.CASE[2][:3], 150 - frames))
        compiled = compile_pinned_speech(canonical(fixture.scene(audio, four=False)), capabilities=offline_profiles(),
                                         scope=self.scope, caption_evidence=opt_in)
        self.assertTrue(compiled.valid, [i.to_dict() for i in compiled.issues])
        revision = compiled.revision
        run_id = self.store.create(revision, request_id=request)
        handlers = offline_handlers()
        if not real_motion:
            handlers["video"] = fixture.fake_motion
        worker = Worker(self.store, handlers=handlers)
        for _ in range(sum(n.kind in ("video", "audio", "silence") for n in revision.nodes)):
            self.assertTrue(worker.tick(run_id), self.store.get_run(run_id)["public_error"])
        self.assertIsNone(self.store.artifact_for_run(run_id, "_timeline"))
        native = self.assets.get(self.store.artifact_for_run(run_id, "voice"))
        witness = SpeechWindowEvidence("voice_placement", "voice", native.revision_id, native.sha256,
            native.metadata["speech"]["request_sha256"], frames, 39600, 16000)
        return run_id, native, witness, handlers

    def public(self, run_id):
        return MotionPreviewAPI(self.workspace, self.scope, enabled=True).run(run_id)

    def assert_redacted_history(self, public, witness, code):
        self.assertEqual(public["exports"], [])
        failures = [e for e in public["events"] if e["kind"] == "failed"]
        self.assertTrue(failures)
        for row in failures:
            self.assertEqual((row["node_id"], row["detail"]), ("compile:timeline", f"{code}: {_GENERIC}"))
        node, = [n for n in public["nodes"] if n["node_id"] == "compile:timeline"]
        self.assertEqual(node["reason"], f"{code}: {_GENERIC}")
        diagnostics = " ".join([public["public_error"], node["reason"], *(row["detail"] for row in failures)])
        for secret in (witness.asset_revision_id, witness.asset_sha256, witness.speech_request_sha256,
                       _PRIVATE, "39600", self.workspace.root.as_posix(), fixture.TEXT):
            self.assertNotIn(secret, diagnostics)

    def test_worker_reports_shortfall_and_excess_only_on_current_scoped_run(self):
        cases = ((74, _SHORT, "74-frame narration slot is 8.333 ms too short"),
                 (76, _EXCESS, "76-frame narration slot leaves 58.333 ms of unexplained silence"))
        for frames, code, detail in cases:
            with self.subTest(frames=frames):
                run_id, original, witness, handlers = self.prepare(f"actual-{frames}", frames=frames)
                raw = self.assets.path(original, verify=True).read_bytes()
                self.assertTrue(Worker(self.store, handlers=handlers).tick(run_id))
                view = self.public(run_id)
                self.assertEqual(view["state"], "hold")
                self.assertEqual(view["public_error"],
                    f"{code}: The {detail}. The saved audio needs 75 frames at 30 fps. Review the edit; the original audio was kept.")
                self.assert_redacted_history(view, witness, code)
                historical_api = V3API(self.workspace, self.scope, enabled=True).run(run_id)
                self.assertNotIn("speech_timing_hold", historical_api)
                self.assertEqual(view["speech_timing_hold"], {
                    "schema_version": "cutline.speech-timing-hold.v1", "code": code,
                    "planned_frames": frames, "required_frames": 75, "fps": 30,
                    "difference_microseconds": 8333 if frames == 74 else 58333,
                    "original_audio_retained": True, "automatic_correction": False})
                self.assertEqual(self.assets.path(original, verify=True).read_bytes(), raw)
                self.assertIsNone(self.store.artifact_for_run(run_id, "_timeline"))
                self.assertIsNone(self.store.artifact_for_run(run_id, "_render"))

                reopened = V3Store(Store(self.workspace.root, require_existing=True), self.scope, initialize=False)
                self.assertEqual(V3API(reopened.legacy, self.scope, enabled=True).run(run_id)["public_error"], view["public_error"])
                self.store.cancel(run_id)
                cancelled = self.public(run_id)
                self.assertEqual(cancelled["public_error"], f"{code}: {_GENERIC}")
                self.assertNotIn("speech_timing_hold", cancelled)
                self.store.resume(run_id)
                resumed = self.public(run_id)
                self.assertIsNone(resumed["public_error"])
                self.assertNotIn(" ms", json.dumps(resumed["events"]))

        other_scope = TrustedScope("b" * 32, "default")
        other = V3Store(Store(self.root / "other"), other_scope)
        with self.assertRaises(APIError) as unavailable:
            V3API(other.legacy, other_scope, enabled=True).run(run_id)
        self.assertEqual(unavailable.exception.status, 404)
        self.assertEqual(self.take.call_count, 2)
        self.network.assert_not_called()

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("node", "ffmpeg", "ffprobe", "prlimit")),
                         "Node and local media tools required for this scoped WSGI fixture")
    def test_review_shows_current_hold_and_explicit_editorial_api_keeps_pinned_source(self):
        from test_v3_review_ui import HumanReviewUI

        self.enterContext(patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0"}, clear=True))
        # This entry point measures eligibility before compiling an edit. Use
        # the same-run, fully decoded native calibration shot, not fake bytes
        # or hand-authored codec metadata that bypass the eligibility contract.
        self.enterContext(patch("cutline.v3.timeline.probe_video", probe_video))
        self.studio = Studio(self.workspace, "timing-hold-fixture")
        self.auth = "Basic " + base64.b64encode(b"owner:timing-hold-fixture").decode()
        self.cookie = ""
        self.run_id, native, _, handlers = self.prepare("editorial-hold", real_motion=True)
        self.call = HumanReviewUI.call.__get__(self)
        self.assertTrue(Worker(self.store, handlers=handlers).tick(self.run_id))
        parent = self.store.load_revision(self.run_id)
        original = self.assets.path(native, verify=True).read_bytes()
        base = f"/api/v3/runs/{self.run_id}"
        self.assertEqual(self.call(base + "/timing-inputs", authenticated=False)["status"], 401)
        inputs = self.call(base + "/timing-inputs")
        self.assertEqual(inputs["status"], 200, inputs)
        view = json.loads(inputs["body"])
        self.assertEqual(view["parent_execution_digest"], parent.digest)
        motion, = view["video"]
        saved_video = self.assets.get(view["sources"][motion["shot_id"]]["revision_id"])
        actual_video = probe_video(self.assets.path(saved_video, verify=True))
        self.assertTrue(actual_video["decode_complete"])
        self.assertEqual(actual_video["codec"], "h264")
        self.assertEqual(saved_video.revision_id, self.store.artifact_for_run(self.run_id, motion["shot_id"]))
        speech = next(e for e in view["audio"] if e["kind"] == "narration")
        self.assertEqual((speech["original_placement"]["duration_frames"], speech["window_frames"]), (74, 75))
        self.assertTrue(all(r["method"] == "GET" for r in HumanReviewUI.dom(self, "speech_timing_hold")))

        request = decisions(parent.manifest, parent.digest, [450], request_id="editorial-hold-correction")
        request["silence"][-1].update(duration_frames=75, reason="Shorten the final quiet beat by one frame.")
        proposal = self.call(base + "/timing-plans", method="POST", body={"api_version": API_VERSION, **request})
        self.assertEqual(proposal["status"], 201, proposal)
        saved = json.loads(proposal["body"])
        self.assertEqual(saved["execution"]["compiler_version"], CAPTION_COMPILER_VERSION)
        self.assertEqual(saved["sources"]["voice"]["revision_id"], native.revision_id)
        self.assertEqual(saved["timeline"]["caption_status"], "measured_utterance_windows")
        self.assertFalse(saved["provider_dispatch_authorized"])
        self.assertIsNone(self.store.artifact_for_run(self.run_id, "_render"))
        admit = f"/api/v3/timing-plans/{saved['plan_id']}/admit"
        admission = {"api_version": API_VERSION, "request_id": "editorial-hold-admission", "confirmed_offline": True}
        refused = self.call(admit, method="POST", body={**admission, "confirmed_offline": False})
        self.assertEqual(json.loads(refused["body"])["code"], "TIMING_OFFLINE_CONSENT")
        self.assertIsNone(self.store.lookup_request(admission["request_id"]))
        admitted = self.call(admit, method="POST", body=admission)
        self.assertEqual(admitted["status"], 201, admitted)
        child = json.loads(admitted["body"])["id"]
        actual = self.store.load_revision(child)
        self.assertEqual(actual.compiler_version, CAPTION_COMPILER_VERSION)
        original_speech = next(n.request["speech"] for n in parent.nodes if n.kind == "audio")
        child_speech = next(n.request for n in actual.nodes if n.kind == "audio")
        self.assertEqual(child_speech["speech"], original_speech)
        self.assertEqual(child_speech["source_revision_id"], native.revision_id)
        with patch("cutline.v3.render.synthesize_pinned_fixture", side_effect=AssertionError("No second take")):
            worker = Worker(self.store, handlers=handlers)
            for _ in range(sum(n.kind in ("video", "audio", "silence") for n in actual.nodes) + 1):
                self.assertTrue(worker.tick(child), self.store.get_run(child)["public_error"])
        self.assertIsNotNone(self.store.artifact_for_run(child, "_timeline"))
        self.assertEqual(self.store.artifact_for_run(child, "voice"), native.revision_id)
        self.assertEqual(self.assets.path(native, verify=True).read_bytes(), original)
        self.assertEqual(self.store.get_run(self.run_id)["state"], "hold")
        self.assertIsNone(self.store.artifact_for_run(self.run_id, "_timeline"))
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        self.take.assert_called_once()
        self.network.assert_not_called()

    def test_typed_mismatch_cannot_publish_if_the_original_wav_changes(self):
        run_id, asset, witness, handlers = self.prepare("changed-wav")
        genuine = handlers["timeline"]
        path = self.assets.path(asset, verify=True)
        raw_before = path.read_bytes()

        def change_after_compile(context, destination):
            try:
                genuine(context, destination)
            except PinnedSpeechWindowMismatch as error:
                self.assertEqual(error.window, witness)
                # Change a PCM byte without changing the file size or header.
                path.write_bytes(raw_before[:-1] + bytes([raw_before[-1] ^ 1]))
                raise PinnedSpeechWindowMismatch(error.window, error.code, _PRIVATE, _PRIVATE) from None

        self.assertTrue(Worker(self.store, handlers={**handlers, "timeline": change_after_compile}).tick(run_id))
        view = self.public(run_id)
        self.assertEqual(view["public_error"], f"{_SHORT}: {_GENERIC}")
        self.assert_redacted_history(view, witness, _SHORT)
        self.assertNotIn("speech_timing_hold", view)
        self.assertNotEqual(path.read_bytes(), raw_before)
        self.assertEqual(self.store.artifact_for_run(run_id, "voice"), asset.revision_id)
        self.assertEqual(self.take.call_count, 1)
        self.network.assert_not_called()

    def test_bad_legacy_foreign_cancelled_and_stale_witnesses_stay_generic(self):
        _, _, foreign, _ = self.prepare("foreign-source")
        for case in ("bool", "wrong-length", "wrong-source", "foreign", "legacy", "cancelled", "stale"):
            with self.subTest(case=case):
                run_id, _, original, _ = self.prepare("bad-" + case, opt_in=case != "legacy")
                claim = self.store.claim_next(run_id)
                self.assertEqual(claim.node_id, "compile:timeline")
                witness = (replace(original, sample_count=True) if case == "bool" else
                           replace(original, sample_count=39601) if case == "wrong-length" else
                           replace(original, speech_request_sha256="a" * 64) if case == "wrong-source" else
                           foreign if case == "foreign" else original)
                if case == "cancelled":
                    self.store.cancel(run_id)
                if case == "stale":
                    self.store.fail(claim, code=_SHORT)
                    prior = self.public(run_id)
                    with self.assertRaises(Conflict):
                        self.store.fail(claim, code=_SHORT, speech_window=witness)
                    self.assertEqual(self.public(run_id), prior)
                else:
                    self.store.fail(claim, code=_SHORT, speech_window=witness)
                view = self.public(run_id)
                self.assertEqual(view["public_error"], f"{_SHORT}: {_GENERIC}")
                self.assert_redacted_history(view, witness, _SHORT)
                self.assertIsNone(self.store.artifact_for_run(run_id, "_timeline"))
        self.assertEqual(self.take.call_count, 8)
        self.network.assert_not_called()

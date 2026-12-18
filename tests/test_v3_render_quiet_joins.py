"""An opted-in normal Studio preview → admit → native worker → Review fixture."""
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.execution import ExecutionRevision, TrustedScope
from cutline.v3.quiet_join_execution import QUIET_JOIN_COMPILER, QUIET_JOIN_MIX_PROFILE, quiet_join_mix_enabled
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.media_probe import ToolRunner, probe_audio
from cutline.v3.store import V3Store
from tools.v3_render_fixture import fixture_manifest
from test_v3_routes import V3Routes


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media tools")
class OrdinaryQuietJoinRender(unittest.TestCase):
    call = V3Routes.call

    def reply(self, status, path, payload=None, **kwargs):
        request = None if payload is None else {"api_version": API_VERSION, **payload}
        actual, _, value = self.call(path, data=request, **kwargs)
        self.assertEqual(actual, status, (path, value if isinstance(value, dict) else type(value)))
        return value

    @staticmethod
    def source_take(root, assets, logical, transcript, *, rate, channels, opening):
        path = root / (logical + ".wav")
        peak, seconds = 5000, 4
        samples = bytearray()
        for i in range(rate * seconds):
            if opening and i >= 39 * rate // 10:
                value = 30
            elif not opening and i < rate // 10:
                value = -28
            elif not opening and i >= 39 * rate // 10:
                value = 0
            else:
                value = round(peak * math.sin(math.tau * (410 if opening else 730) * i / rate))
            samples.extend(struct.pack("<h", value) if channels == 1
                           else struct.pack("<hh", value, value * 6 // 7))
        with wave.open(str(path), "wb") as output:
            output.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
            output.writeframes(samples)
        meta = probe_audio(path)
        # This is a timed tone fixture with local synthetic labels, not speech
        # or evidence that a content-level intelligibility check was performed.
        meta["alignment"] = {"precision": "utterance_window",
            "method": "offline-flite-measured-utterances-v1",
            "transcript_sha256": sha256(transcript.encode()).hexdigest(),
            "cues": [{"text": transcript, "start_sample": 0 if opening else rate // 10,
                      "end_sample": 39 * rate // 10}]}
        return assets.ingest(path, asset_id=logical, kind="audio", metadata=meta, provenance="synthetic_offline")

    def test_actual_normal_render_keeps_both_takes_and_silence_and_binds_join_treatment(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1",
            "CUTLINE_ENABLE_LIVE": "0"}, clear=True))
        denied = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        legacy = Store(root / "studio")
        self.studio = Studio(legacy, "quiet-join-ordinary-fixture")
        self.auth = self.studio.credential
        scope = TrustedScope("owner", "default")
        graph = V3Store(legacy, scope)
        assets = AssetStore(graph)
        manifest = fixture_manifest(2)
        sources = {}
        for index, (logical, words, rate, channels) in enumerate((("opening", "Opening calibration.", 24000, 1),
                ("closing", "Closing calibration.", 48000, 2))):
            sources[logical] = self.source_take(root, assets, logical, words,
                                              rate=rate, channels=channels, opening=index == 0)
            manifest["audio"].insert(index, {"id": logical, "kind": "narration", "text": words,
                "planned_duration_frames": 120, "measured_duration_frames": None, "depends_on": []})
            manifest["timeline"]["audio"].insert(index, {"id": logical + "_placement", "audio_id": logical,
                "start_frame": index * 120, "duration_frames": 120, "source_in_frame": 0})
        manifest["audio"][-1]["planned_duration_frames"] = 480
        manifest["timeline"]["audio"][-1].update(start_frame=240, duration_frames=480)
        request = {"mode": "offline", "manifest": manifest,
                   "asset_bindings": {logical: asset.revision_id for logical, asset in sources.items()}}

        original = self.reply(200, "/api/v3/plans", request)
        os.environ["CUTLINE_V3_QUIET_JOINS"] = "1"
        self.studio = Studio(legacy, "quiet-join-ordinary-fixture")
        self.auth = self.studio.credential
        opted_in = self.reply(200, "/api/v3/plans", request)
        self.assertNotEqual(opted_in["digest"], original["digest"])
        with graph.tx(False) as cx:
            raw_plan = cx.execute("SELECT document FROM v3_api_plans WHERE id=?", (original["plan_id"],)).fetchone()
            self.assertFalse(quiet_join_mix_enabled(ExecutionRevision.from_dict(json.loads(raw_plan[0]))))
        forged = self.reply(400, "/api/v3/plans", {**request, "quiet_join_mix_enabled": True})
        self.assertEqual(forged["code"], "REQUEST_FIELDS")
        rid = self.reply(201, "/api/v3/runs", {"plan_id": opted_in["plan_id"],
            "request_id": "ordinary-quiet-join", "confirmed_offline": True})["id"]
        revision = graph.load_revision(rid)
        self.assertTrue(quiet_join_mix_enabled(revision))
        self.assertEqual(revision.compiler_version, QUIET_JOIN_COMPILER)
        # The untouched predecessor parser cannot mistake this for its own
        # compiler/version, so a software rollback cannot render silently.
        with self.assertRaises(ValueError):
            ExecutionRevision.from_dict(revision.to_dict())

        # Restart with capability off: existing pinned job retains its exact
        # taper policy, whereas a fresh preview again has the historical pin.
        del os.environ["CUTLINE_V3_QUIET_JOINS"]
        legacy = Store(legacy.root, require_existing=True)
        self.studio = Studio(legacy, "quiet-join-ordinary-fixture")
        self.auth = self.studio.credential
        self.assertEqual(self.reply(200, "/api/v3/plans", request)["digest"], original["digest"])
        self.assertEqual(self.reply(409, "/api/v3/runs", {"plan_id": opted_in["plan_id"],
            "request_id": "not-admitted-before-disable", "confirmed_offline": True})["code"],
            "QUIET_JOIN_PROFILE_DISABLED")
        replay = self.reply(201, "/api/v3/runs", {"plan_id": opted_in["plan_id"],
            "request_id": "ordinary-quiet-join", "confirmed_offline": True})
        self.assertEqual((replay["id"], replay["replayed"]), (rid, True))
        worker = WorkspaceWorker(self.studio, None, "default", legacy).v3
        worker.run_until_idle(rid)
        graph = V3Store(legacy, scope, initialize=False)
        assets = AssetStore(graph)
        path = f"/api/v3/runs/{rid}"
        view = self.reply(200, path)
        self.assertEqual(view["state"], "review", view["public_error"])
        ids = graph.completed_assets(rid)
        self.assertEqual({name: ids[name] for name in sources}, request["asset_bindings"])
        for name, source in sources.items():
            self.assertEqual(assets.get(ids[name]), source)
            self.assertEqual(sha256(assets.path(source, verify=True).read_bytes()).hexdigest(), source.sha256)
        for visual in manifest["shots"]:
            self.assertEqual(assets.get(ids[visual["id"]]).metadata["native_audio_streams"], 1)
        rendered = assets.get(ids["_render"])
        mix = rendered.metadata["verification"]["mix"]
        evidence = mix["quiet_join_mix"]
        self.assertEqual(evidence["profile"], QUIET_JOIN_MIX_PROFILE)
        self.assertNotEqual(evidence["original_pcm_sha256"], evidence["pcm_sha256"])
        self.assertEqual(len(evidence["joins"]), 1)
        join = evidence["joins"][0]
        self.assertEqual((join["status"], join["join_sample"], join["sample_range"]),
                         ("tapered", 192000, [191760, 192240]))
        self.assertEqual(join["source_revisions"], [sources["opening"].revision_id, sources["closing"].revision_id])
        self.assertTrue(all(step > 0 for step in join["join_step_before_s16"]))
        self.assertEqual(join["join_step_after_s16"], [0, 0])
        output = self.reply(200, path + "/exports/" + rendered.revision_id)
        self.assertEqual(sha256(output).hexdigest(), rendered.sha256)
        vtt = self.reply(200, path + "/exports/" + ids["_captions"])
        self.assertIn(b"00:00:04.100 --> 00:00:07.900", vtt)
        self.assertIn(b"Closing calibration.", vtt)
        self.assertEqual(sha256(vtt).hexdigest(), assets.get(ids["_captions"]).sha256)
        self.assertEqual(rendered.metadata["frame_count"], 720)
        pcm = root / "decoded.wav"
        ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-threads", "1",
            "-protocol_whitelist", "file", "-i", str(assets.path(rendered, verify=True)), "-vn",
            "-map", "0:a:0", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(pcm)],
            cwd=root, timeout=60, file_limit=5_000_000)
        decoded = probe_audio(pcm, duration_tolerance_samples=1024)
        self.assertEqual(decoded["clipped_samples"], 0)
        self.assertTrue(720 * 1600 <= decoded["sample_count"] <= 720 * 1600 + 1024)
        with wave.open(str(pcm), "rb") as stream:
            for second in (1, 5):
                stream.setpos(second * 48000)
                self.assertTrue(any(abs(l) > 200 and abs(r) > 200
                                    for l, r in struct.iter_unpack("<hh", stream.readframes(4800))))
            stream.setpos(9 * 48000)
            self.assertLessEqual(max(abs(channel) for frame in struct.iter_unpack("<hh", stream.readframes(4800))
                                     for channel in frame), 1)
        edit = {"request_id": "trim-with-pinned-quiet-join", "parent_execution_digest": revision.digest,
            "reason": "Trim the first visual without replacing either narration take.",
            "video": [
                {"placement_id": "video_0", "source_in_frame": 0, "duration_frames": 255,
                 "reason": "Trim fifteen frames from the first moving sample."},
                {"placement_id": "video_1", "source_in_frame": 0, "duration_frames": 450,
                 "reason": "Keep the whole second moving sample."}],
            "silence": [{"placement_id": "quiet_placement", "duration_frames": 465,
                         "reason": "Keep intentional silence to the revised ending."}]}
        self.assertEqual(self.reply(409, path + "/timing-plans", edit)["code"], "QUIET_JOIN_PROFILE_DISABLED")
        os.environ["CUTLINE_V3_QUIET_JOINS"] = "1"
        self.studio = Studio(legacy, "quiet-join-ordinary-fixture")
        self.auth = self.studio.credential
        measured_edit = self.reply(201, path + "/timing-plans", edit)
        self.assertEqual(measured_edit["execution"]["compiler_version"], QUIET_JOIN_COMPILER)
        del os.environ["CUTLINE_V3_QUIET_JOINS"]
        self.studio = Studio(legacy, "quiet-join-ordinary-fixture")
        self.auth = self.studio.credential
        self.assertEqual(self.reply(409, f"/api/v3/timing-plans/{measured_edit['plan_id']}/admit",
            {"request_id": "cannot-admit-quiet-join-edit-disabled", "confirmed_offline": True})["code"],
            "QUIET_JOIN_PROFILE_DISABLED")
        self.assertIsNone(graph.lookup_request("not-admitted-before-disable"))
        with graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
        denied.assert_not_called()

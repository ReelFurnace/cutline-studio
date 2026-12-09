import base64
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline import continuity, media, providers
from cutline.db import Store, storyboard
from cutline.engine import Engine
from cutline.legacy_polling import StageDeferred


class ReferenceGuidance(unittest.TestCase):
    def test_worker_uses_edited_frame_and_reuses_receipt_after_restart(self):
        with TemporaryDirectory() as root, patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE":"1"}):
            store = Store(root)
            rid = store.create("A growing person", "Aoede", "live", 500)
            directory = Path(root)/rid
            directory.mkdir()
            first = directory/"shot-1.mp4"
            # The raw tail is blue, but the visible first two seconds are red.
            media.ff("-f","lavfi","-i","color=c=red:s=240x320:r=30:d=2",
                     "-f","lavfi","-i","color=c=blue:s=240x320:r=30:d=1",
                     "-filter_complex","[0:v][1:v]concat=n=2:v=1:a=0",
                     "-c:v","libx264","-threads",1,first)
            manifest = [
                {"beat":1,"frames":60},
                {"beat":2,"frames":60,"seconds":3,"model":providers.VIDEO_MODEL,
                 "prompt":"Continue growing","reference_mode":"omni-reference-v1","ceiling":26},
            ]
            with store.tx() as cx:
                cx.execute("UPDATE runs SET manifest=?,state='running' WHERE id=?",
                           (json.dumps(manifest),rid))
            engine = Engine(store,providers.Live(key="fixture"),poll_delay=0)
            shot = manifest[1]
            options = dict(provider=providers.VIDEO_PROVIDER,ceiling=26,shot=shot,
                           prepare_shot=lambda: continuity.prepare(store,rid,directory,shot,manifest))
            with patch.dict("os.environ",{"CUTLINE_REFERENCE_PILOT_RUN":rid}), \
                    patch("cutline.providers.json_body",side_effect=[
                    {"id":"fixture_receipt"},providers.ProviderError("Interrupted")]) as http:
                with self.assertRaises(StageDeferred):
                    engine.stage({"id":rid},directory,"shot 2",12,"shot-2.mp4",None,**options)
                with self.assertRaisesRegex(providers.ProviderError,"Interrupted"):
                    engine.stage({"id":rid},directory,"shot 2",12,"shot-2.mp4",None,**options)
            payload = http.call_args_list[0].args[1]
            self.assertNotIn("generation_config",payload)
            self.assertIn("not as interpolation frames",payload["input"][-1]["text"])
            self.assertEqual(len(payload["input"]),3)
            self.assertEqual(payload["response_format"]["duration"],"3s")
            with store.tx(False) as cx:
                saved = json.loads(cx.execute("SELECT manifest FROM runs WHERE id=?",(rid,)).fetchone()[0])
            for item, digest, offset in zip(payload["input"][:2],saved[1]["reference_digests"],(29,59)):
                self.assertEqual(item["mime_type"],"image/jpeg")
                blob = base64.b64decode(item["data"])
                self.assertEqual(hashlib.sha256(blob).hexdigest(),digest)
                pixel = media.ff("-i",directory/f"continuity-1-{offset}.jpg","-vf","scale=1:1",
                                 "-pix_fmt","rgb24","-f","rawvideo","-")
                self.assertGreater(pixel[0],200)
                self.assertLess(pixel[2],40)
            (directory/"continuity-1-59.jpg").unlink()
            accepted_bytes=b"example accepted media bytes"
            completed={"id":"fixture_receipt","status":"completed","steps":[{"type":"model_output", "content":[{
                "type":"video","mime_type":"video/mp4","data":base64.b64encode(accepted_bytes).decode()}]}]}
            with patch("cutline.providers.json_body",return_value=completed) as http:
                restarted=Engine(store,providers.Live(key="fixture"),poll_delay=0)
                with self.assertRaises(StageDeferred):
                    restarted.stage({"id":rid},directory,"shot 2",12,"shot-2.mp4",None,**options)
                restarted.stage(
                    {"id":rid},directory,"shot 2",12,"shot-2.mp4",None,**options)
            http.assert_called_once()
            self.assertTrue(http.call_args.args[0].endswith("/fixture_receipt"))
            self.assertEqual((directory/"shot-2.mp4").read_bytes(),accepted_bytes)
            self.assertEqual(store.view(rid)["exposure"],26)

    def test_new_edit_pins_mode_and_budget_without_enrolling_old_edits(self):
        from test_visual_continuity import PLAN, TOPIC, narration_response, text_response
        with TemporaryDirectory() as root, patch.dict("os.environ",
                {"CUTLINE_ENABLE_LIVE":"1"}):
            store = Store(root)
            rid = store.create(TOPIC,"Aoede","live",500)
            directory = Path(root)/rid
            directory.mkdir()
            (directory/"preflight.mp4").touch()
            def text_and_voice(url, body, *_args, **_kwargs):
                return text_response(PLAN) if url.endswith(":generateContent") else narration_response()
            engine = Engine(store, providers.Live(key="fixture"))
            observed = []
            stage = engine.stage
            def intercept(*args, **kwargs):
                if kwargs.get("shot"):
                    observed.append((kwargs["shot"], bool(kwargs["prepare_shot"])))
                    return
                if args[2] in ("export","captions"):
                    return
                return stage(*args, **kwargs)
            with patch.object(engine,"stage",side_effect=intercept), \
                    patch("cutline.providers.json_body",side_effect=text_and_voice), \
                    patch.dict("os.environ", {"CUTLINE_REFERENCE_PILOT_RUN":rid}), \
                    patch.object(store,"check_budget", wraps=store.check_budget) as budget:
                for _ in range(8):
                    self.assertTrue(engine.tick())
                    if observed:
                        break
            self.assertEqual([guided for _,guided in observed],[False,True,True,True])
            self.assertEqual([shot["ceiling"] for shot,_ in observed],[56,58,58,58])
            self.assertEqual(budget.call_args.args[-1],230)
            with store.tx(False) as cx:
                before = cx.execute("SELECT manifest FROM runs WHERE id=?",(rid,)).fetchone()[0]
                run = dict(cx.execute("SELECT * FROM runs WHERE id=?",(rid,)).fetchone())
            observed.clear()
            with patch.object(engine,"stage",side_effect=intercept), \
                    patch.dict("os.environ", {"CUTLINE_REFERENCE_PILOT_RUN":""}):
                engine.run(run)
            self.assertEqual([guided for _,guided in observed],[False,True,True,True])
            # A pre-upgrade pinned manifest stays text-only even when the pilot is enabled.
            legacy = json.loads(before)
            for shot in legacy:
                if shot.pop("reference_mode",None):
                    shot["ceiling"] -= 2 * continuity.REFERENCE_CENTS
            with store.tx() as cx:
                cx.execute("UPDATE runs SET manifest=? WHERE id=?",(json.dumps(legacy),rid))
            observed.clear()
            with patch.object(engine,"stage",side_effect=intercept), \
                    patch.dict("os.environ", {"CUTLINE_REFERENCE_PILOT_RUN":rid}):
                engine.run(run)
            self.assertEqual([guided for _,guided in observed],[False]*4)

    def test_changed_pinned_image_refuses_to_dispatch(self):
        with TemporaryDirectory() as root:
            store = Store(root)
            rid = store.create("A growing person","Aoede","live",500)
            directory = Path(root)/rid
            directory.mkdir()
            for offset in (29,59):
                (directory/f"continuity-1-{offset}.jpg").write_bytes(b"\xff\xd8different\xff\xd9")
            manifest = [{"beat":1,"frames":60},{"beat":2,"reference_digests":["old","old"]}]
            engine = Engine(store,providers.Live(key="fixture"))
            with patch.dict("os.environ",{"CUTLINE_REFERENCE_PILOT_RUN":rid}), \
                    patch.object(store,"dispatch") as dispatch, self.assertRaisesRegex(media.MediaError,"changed"):
                engine.stage({"id":rid},directory,"shot 2",12,"shot-2.mp4",None,
                             shot=manifest[1],provider=providers.VIDEO_PROVIDER,ceiling=26,
                             prepare_shot=lambda:continuity.prepare(store,rid,directory,manifest[1],manifest))
            dispatch.assert_not_called()

    def test_review_has_correct_cuts_without_provider_metadata(self):
        shots = [{"beat":i,"frames":75,"text":f"Line {i}","model":"private-mode","reference_digests":["private"],
                  "prompt":f"Subject: keeper | Action: event {i} | End state: done"}
                 for i in range(1,5)]
        expected = [{"beat":i,"start":(i-1)*2.5,"end":i*2.5,"narration":f"Line {i}","action":f"event {i}"}
                    for i in range(1,5)]
        self.assertEqual(storyboard(json.dumps(shots)),expected)
        shots[0]["prompt"] = "Legacy visual"
        expected[0]["action"] = ""
        self.assertEqual(storyboard(json.dumps(shots)),expected)
        shots[0]["frames"] = True
        self.assertEqual(storyboard(json.dumps(shots)),[])
        self.assertEqual(storyboard("not json"),[])

    def test_only_named_private_run_can_enroll_and_old_global_switch_is_ignored(self):
        from uuid import uuid4
        target, other = str(uuid4()), str(uuid4())
        with patch.dict("os.environ", {"CUTLINE_VISUAL_REFERENCES":"1"},clear=True):
            self.assertFalse(continuity.pilot_allowed(target))
            with patch.dict("os.environ", {"CUTLINE_REFERENCE_PILOT_RUN":target}):
                self.assertTrue(continuity.pilot_allowed(target))
                self.assertFalse(continuity.pilot_allowed(other))
                for flag in ("CUTLINE_REQUIRE_EXISTING_DATA","CUTLINE_PUBLIC_LIVE","CUTLINE_PUBLIC_SIGNUP"):
                    with self.subTest(flag=flag), patch.dict("os.environ", {flag:"1"}):
                        self.assertFalse(continuity.pilot_allowed(target))
                        with self.assertRaisesRegex(media.MediaError,"private test deployment"):
                            continuity.prepare(None,target,None,None,None)

    def test_unset_or_retargeted_selector_stops_new_guided_dispatch(self):
        from uuid import uuid4
        with TemporaryDirectory() as root:
            store=Store(root)
            rid=store.create("Private pilot shot", "Aoede", "live", 500)
            directory=Path(root)/rid
            directory.mkdir()
            shot={"beat":2,"reference_mode":"omni-reference-v1"}
            engine=Engine(store,providers.Live(key="fixture"))
            for target in ("",str(uuid4())):
                with self.subTest(target=target), patch.dict("os.environ",{
                        "CUTLINE_REFERENCE_PILOT_RUN":target},clear=True), \
                        patch.object(store,"dispatch") as dispatch, \
                        patch("cutline.providers.json_body") as http:
                    with self.assertRaisesRegex(media.MediaError,"selected in the private test deployment"):
                        engine.stage({"id":rid},directory,"shot 2",12,"shot-2.mp4",None,
                                     shot=shot,provider=providers.VIDEO_PROVIDER,ceiling=26,
                                     prepare_shot=lambda: continuity.prepare(store,rid,directory,shot,[]))
                    dispatch.assert_not_called()
                    http.assert_not_called()
            self.assertEqual(store.view(rid)["exposure"],0)
            self.assertEqual(store.view(rid)["steps"][0]["state"],"ready")

    def test_guided_wire_adapter_fails_closed_without_images(self):
        with patch("cutline.providers.json_body") as http:
            with self.assertRaisesRegex(providers.DefiniteRejection,"no request was sent"):
                providers.Live(key="fixture").submit({"prompt":"continue","reference_mode":"omni-reference-v1"})
            http.assert_not_called()

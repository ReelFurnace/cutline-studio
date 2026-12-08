import base64
import copy
import json
from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

from cutline import media, providers
from cutline.db import Conflict, Store
from cutline.duration import load_plan, measured_shot_seconds, plan_duration
from cutline.engine import Engine
from cutline.server import Studio
from test_visual_continuity import PLAN, clip_response, text_response

REQUEST = "1eeeeeee-1122-3344-5566-123456789abc"


def quote(seconds, cap=2000):
    return plan_duration(seconds,cap,script_cents=10,voice_cents=10,video_cents_per_second=8)


class MinimumDuration(unittest.TestCase):
    def test_planner_budget_and_provider_bounds(self):
        self.assertEqual([quote(x).beats for x in (30,45,120,180)], [4,6,15,23])
        self.assertEqual(load_plan(json.dumps(quote(45).snapshot())), quote(45))
        with self.assertRaisesRegex(ValueError,"budget"):
            quote(180,1600)
        with self.assertRaisesRegex(ValueError,"budget"):
            quote(10**60)
        with self.assertRaisesRegex(ValueError,"below"):
            measured_shot_seconds(quote(30),[225,225,225,224],fps=30)
        self.assertEqual(measured_shot_seconds(quote(30),[225]*4,fps=30),(8,8,8,8))
        self.assertEqual(measured_shot_seconds(quote(30),[360]*4,fps=30),(12,12,12,12))
        with self.assertRaisesRegex(ValueError,"full-motion"):
            measured_shot_seconds(quote(30),[451]*4,fps=30)

    def test_new_minimum_is_fenced_from_old_workers_and_pinned_to_id(self):
        with TemporaryDirectory() as d:
            store=Store(d)
            topic="What if this city doubled in height?"
            rid=store.create(topic,"Aoede","live",800,REQUEST,minimum_seconds=45,allow_duration=True)
            self.assertEqual(store.view(rid)["minimum_duration_seconds"],45)
            self.assertEqual(store.create(topic,"Aoede","live",800,REQUEST,minimum_seconds=45),rid)
            with self.assertRaises(Conflict):
                store.create(topic,"Aoede","live",800,REQUEST,minimum_seconds=46,allow_duration=True)
            with self.assertRaises(sqlite3.IntegrityError), store.tx() as cx:
                cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
            self.assertEqual(store.view(rid)["state"],"queued")
            with self.assertRaisesRegex(ValueError,"not enabled"):
                store.create(topic,"Aoede","live",800,minimum_seconds=45)
            with self.assertRaisesRegex(ValueError,"budget"):
                store.create(topic,"Aoede","live",400,minimum_seconds=60,allow_duration=True)
            old=store.create(topic,"Aoede","live",400)
            with store.tx() as cx:
                # The old statement is still valid for a legacy row.
                cx.execute("UPDATE runs SET state='running' WHERE id=?",(old,))
            self.assertEqual(store.view(old)["state"],"running")
            self.assertEqual(store.view(rid)["exposure"],0)

    def test_create_api_exposes_floor_only_when_enabled_and_keeps_pending_id(self):
        with TemporaryDirectory() as d, patch.dict("os.environ", {
            "CUTLINE_ENABLE_LIVE":"1", "CUTLINE_GEMINI_KEY":"fixture_gemini_key_not_a_real_secret",
            "CUTLINE_ENABLE_MINIMUM_DURATION":"0",
        }):
            store=Store(d)
            studio=Studio(store,"fixture-password")
            def hit(method,path,data=None):
                e={}
                setup_testing_defaults(e)
                payload=json.dumps(data).encode() if data else b""
                e.update(REQUEST_METHOD=method,PATH_INFO=path,CONTENT_TYPE="application/json",CONTENT_LENGTH=str(len(payload)),
                         HTTP_X_CUTLINE_INTENT="studio",HTTP_AUTHORIZATION="Basic "+base64.b64encode(b"owner:fixture-password").decode())
                e["wsgi.input"]=BytesIO(payload)
                status=[]
                return_payload=b"".join(studio(e,lambda value,_headers:status.append(value))).decode()
                return status[0],json.loads(return_payload)
            payload={"topic":"An example for a 45 second minimum","voice":"Aoede",
                     "mode":"live","cap":800,"confirmed":True,"request_id":REQUEST,
                     "minimum_duration_seconds":45}
            self.assertFalse(hit("GET","/api/runs")[1]["minimum_duration_enabled"])
            self.assertTrue(hit("POST","/api/runs",payload)[0].startswith("400"))
            self.assertEqual(store.list(),[])
            with patch.dict("os.environ", {"CUTLINE_ENABLE_MINIMUM_DURATION":"1"}):
                self.assertTrue(hit("GET","/api/runs")[1]["minimum_duration_enabled"])
                status,result=hit("POST","/api/runs",payload)
                self.assertTrue(status.startswith("201"),result)
            self.assertEqual(hit("POST","/api/runs",payload)[1]["id"],result["id"])
            self.assertEqual(store.view(result["id"])["minimum_duration_seconds"],45)
            self.assertEqual(store.view(result["id"])["exposure"],0)

    def run_with_fakes(self, seconds_per_beat):
        with TemporaryDirectory() as d:
            store=Store(d)
            rid=store.create("Why height changes", "Aoede","live",800,
                             minimum_seconds=45,allow_duration=True)
            directory=store.root/rid
            directory.mkdir()
            (directory/"preflight.mp4").touch()
            plan=copy.deepcopy(PLAN)
            plan["beats"].extend([
                {"narration":"Look again at the same building for a concrete reference as the athlete steadies themself.",
                 "action":"The same athlete steadies their feet against the concrete steps.",
                 "end_state":"The athlete steadies their orange sleeves on the wall."},
                {"narration":"The final view shows the difference between being taller and being built to carry more weight.",
                 "action":"The camera pulls wide on the same athlete and the recognizable blue marker.",
                 "end_state":"The blue marker remains visible beside the same athlete."},
            ])
            shots=[]; clips=[]; speech=[]; script=[]
            def call(url,payload=None,*_args,**_kwargs):
                if url.endswith(":generateContent"):
                    script.append(payload)
                    return text_response(plan)
                if url == providers.GOOGLE_INTERACTIONS and isinstance(payload["input"],list):
                    speech.append(payload)
                    return {"status":"completed","steps":[{"type":"model_output","content":[{
                        "type":"audio","mime_type":"audio/pcm",
                        "data":base64.b64encode(b"\1\0" * (24_000*seconds_per_beat)).decode(),
                    }]}]}
                if url == providers.GOOGLE_INTERACTIONS:
                    clips.append(payload)
                    return {"id":f"fixture_shot_{len(clips)}"}
                return clip_response(url.rsplit("/",1)[-1])
            def render(path,_directory,manifest):
                shots.extend(manifest)
                path.write_bytes(b"fixture output")

            with patch.dict("os.environ",{"CUTLINE_ENABLE_LIVE":"1"}), \
                    patch("cutline.engine.shutil.which",return_value="/fixture"), \
                    patch("cutline.providers.json_body",side_effect=call), \
                    patch("cutline.media.checked_clip"), patch("cutline.media.verify"), \
                    patch("cutline.media.render",side_effect=render):
                self.assertTrue(Engine(store,live=providers.Live(key="fixture")).tick())
            self.assertEqual(len(script),1)
            self.assertEqual(len(speech),6)
            cfg=script[0]["generationConfig"]["responseJsonSchema"]["properties"]["beats"]
            self.assertEqual((cfg["minItems"],cfg["maxItems"]),(6,6))
            self.assertIn("at least 45 seconds",script[0]["systemInstruction"]["parts"][0]["text"])
            return store.view(rid),shots,clips

    def test_worker_keeps_natural_54_seconds_for_minimum_45(self):
        result,shots,clips=self.run_with_fakes(9)
        self.assertEqual(result["state"],"review",result["public_error"])
        self.assertEqual(result["storyboard"][-1]["end"],54)
        self.assertEqual([s["seconds"] for s in shots],[9]*6)
        self.assertEqual(len(clips),6)
        self.assertTrue(all("pace" not in s for s in shots))

    def test_worker_holds_42_seconds_without_buying_a_video(self):
        result,shots,clips=self.run_with_fakes(7)
        self.assertEqual(result["state"],"hold")
        self.assertIn("below the 45s minimum",result["public_error"])
        self.assertEqual(result["exposure"],70)
        self.assertEqual(shots,[])
        self.assertEqual(clips,[])

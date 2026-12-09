import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import uuid
import wave
from wsgiref.util import setup_testing_defaults

from cutline import media
from cutline.db import Conflict, Store
from cutline.legacy_polling import StageDeferred
from cutline.engine import Engine
from cutline.providers import Live, ProviderError
from cutline.server import Studio


class State(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name)

    def create(self,mode="live"):
        return self.store.create("Why sunsets are red","Kore",mode,500 if mode=="live" else 0)

    def running(self,rid):
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
        path = self.store.root/rid
        path.mkdir(exist_ok=True)
        return {"id":rid},path

    def test_duplicate_submission_is_atomic(self):
        request = str(uuid.uuid4())
        def send(_):
            return self.store.create("Different planets","Kore","live",500,request)
        with ThreadPoolExecutor(max_workers=8) as workers:
            self.assertEqual(1,len(set(workers.map(send,range(16)))))
        with self.assertRaises(Conflict):
            self.store.create("Different planets","Puck","live",500,request)
        self.assertEqual(len(self.store.list()),1)

    def test_budget_denial_writes_no_reservation_and_cannot_override(self):
        rid = self.create()
        self.running(rid)
        self.store.step(rid,"first",1,"gemini_omni",400)
        self.store.dispatch(rid,"first")
        self.store.transition(rid,"first","done")
        self.store.step(rid,"second",2,"gemini_omni",101)
        with self.assertRaisesRegex(Conflict,"run spending"):
            self.store.dispatch(rid,"second")
        self.assertEqual(self.store.view(rid)["exposure"],400)
        self.assertEqual(self.store.view(rid)["steps"][1]["state"],"ready")

    def test_workspace_budget_counts_unresolved_past_window(self):
        for _ in range(4):
            rid = self.create()
            self.running(rid)
            self.store.step(rid,"shot",1,"gemini_omni",500)
            self.store.dispatch(rid,"shot")
        with self.store.tx() as cx:
            cx.execute("UPDATE budget_records SET created=0")
        rid = self.create()
        self.running(rid)
        self.store.step(rid,"shot",1,"gemini_omni",1)
        with self.assertRaisesRegex(Conflict,"UTC day"):
            self.store.dispatch(rid,"shot")

    def test_network_error_never_resubmits(self):
        rid = self.create()
        run,work = self.running(rid)
        def network(_):
            raise ProviderError("simulated loss")
        engine = Engine(self.store)
        with self.assertRaisesRegex(ProviderError,"avoid charging twice"):
            engine.stage(run,work,"narration",1,"voice.wav",network,provider="gemini",ceiling=10)
        self.store.hold(rid,"Network loss")
        with self.assertRaisesRegex(Conflict,"reconciliation"):
            self.store.resume(rid)
        self.assertEqual(self.store.view(rid)["exposure"],10)

    def test_restart_unknown_dispatch_fails_closed(self):
        rid=self.create()
        run,work=self.running(rid)
        self.store.step(rid,"shot",1,"gemini_omni",80)
        self.store.dispatch(rid,"shot")
        with self.assertRaisesRegex(ProviderError,"avoid charging twice"):
            Engine(self.store).stage(run,work,"shot",1,"shot.mp4",lambda _:self.fail("replayed"),
                                     provider="gemini_omni",ceiling=80,shot={})
        self.assertEqual(self.store.view(rid)["steps"][0]["state"],"uncertain")

    def test_restart_adopts_atomic_output_without_provider_call(self):
        rid=self.create()
        run,work=self.running(rid)
        self.store.step(rid,"narration",1,"gemini",10)
        self.store.dispatch(rid,"narration")
        media.atomic(work/"voice.wav",lambda p:p.write_bytes(b"already durable"))
        got=Engine(self.store).stage(run,work,"narration",1,"voice.wav",lambda _:self.fail("replayed"),
                                    provider="gemini",ceiling=10)
        self.assertEqual(got.read_bytes(),b"already durable")
        self.assertEqual(self.store.view(rid)["steps"][0]["state"],"done")

    def test_accepted_receipt_survives_download_validation_failure(self):
        rid=self.create()
        run,work=self.running(rid)
        shot={"frames":100}
        calls=[]
        class Adapter:
            def submit(self,_):
                calls.append("submit")
                return "receipt-001"
            def poll(self,receipt):
                calls.append(receipt)
                return {"status":"completed"}
            def download(self,p,_):
                p.write_bytes(b"invalid" if calls.count("receipt-001")==1 else b"valid")
        def validate(p):
            if p.read_bytes()!=b"valid":
                raise media.MediaError("not yet valid")
        with self.assertRaisesRegex(media.MediaError,"not yet"):
            for _ in range(3):
                try:
                    Engine(self.store,Adapter(),poll_delay=0).stage(run,work,"shot",1,"shot.mp4",None,
                        provider="gemini_omni",ceiling=80,shot=shot,validate=validate)
                except StageDeferred:
                    continue
        self.assertFalse((work/"shot.mp4").exists())
        self.store.hold(rid,"Try same result URL")
        self.store.resume(rid)
        self.running(rid)
        for _ in range(3):
            try:
                Engine(self.store,Adapter(),poll_delay=0).stage(run,work,"shot",1,"shot.mp4",None,
                    provider="gemini_omni",ceiling=80,shot=shot,validate=validate)
                break
            except StageDeferred:
                pass
        else:
            self.fail("Accepted output did not recover within bounded units")
        self.assertEqual(calls,["submit","receipt-001","receipt-001"])
        self.assertEqual(self.store.view(rid)["exposure"],80)

    def test_explicit_replacement_keeps_failed_charge_and_remaining_cost(self):
        rid=self.create()
        self.running(rid)
        manifest=[{"beat":1,"ceiling":180},{"beat":2,"ceiling":80}]
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET manifest=? WHERE id=?",(json.dumps(manifest),rid))
        self.store.step(rid,"shot 1",1,"gemini_omni",180)
        self.store.dispatch(rid,"shot 1")
        self.store.transition(rid,"shot 1","accepted",receipt="rejected-001")
        self.store.transition(rid,"shot 1","rejected")
        self.store.hold(rid,"terminal proof")
        with self.assertRaises(Conflict):
            self.store.resume(rid)
        with self.assertRaises(Conflict):
            self.store.replace_rejected(rid,179)
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET cap=439 WHERE id=?",(rid,))
        with self.assertRaisesRegex(Conflict,"run spending"):
            self.store.replace_rejected(rid,180)
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET cap=440 WHERE id=?",(rid,))
        self.store.replace_rejected(rid,180)
        self.assertEqual(self.store.view(rid)["exposure"],180)
        with self.assertRaises(Conflict):
            self.store.replace_rejected(rid,180)
        self.running(rid)
        self.store.dispatch(rid,"shot 1")
        self.store.transition(rid,"shot 1","accepted",receipt="replacement-002")
        self.store.transition(rid,"shot 1","done",artifact="shot-1.mp4")
        self.assertEqual(self.store.view(rid)["exposure"],360)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT request_id FROM replaced_attempts WHERE run_id=?",(rid,)).fetchone()[0],
                             "rejected-001")

    def test_whole_invalid_edit_fails_before_buying_any_shot(self):
        rid=self.create()
        with patch("cutline.media.ff"), patch("cutline.media.probe"):
            class Adapter:
                enabled=True
                def script(self,p,topic):
                    p.write_text(json.dumps(media.FIXTURE))
                def narrate(self,p,text,voice,*,beat=None):
                    media.wav_pcm(p,b"\0"*(3*48000))
                def submit(self,_):
                    raise AssertionError("paid shot must not dispatch")
            work=self.store.root/rid
            work.mkdir()
            (work/"preflight.mp4").touch()
            engine=Engine(self.store,Adapter())
            for _ in range(7):
                if self.store.view(rid)["state"]!="queued":
                    break
                engine.tick()
        data=self.store.view(rid)
        self.assertIn("safe pacing limits",data["public_error"])
        self.assertEqual(data["exposure"],50)
        self.assertTrue(all("shot" not in s["name"] for s in data["steps"]))

    @unittest.skipUnless(shutil.which("ffmpeg"),"requires FFmpeg")
    def test_saved_long_aoede_narration_is_paced_without_repurchase(self):
        rid=self.create()
        root=self.store.root/rid
        root.mkdir()
        (root/"preflight.mp4").touch()
        durations=(9.79,12.16,10.8,10.55)
        paths=[]
        for i,seconds in enumerate(durations,1):
            path=root/f"voice-{i}.wav"
            media.wav_pcm(path,b"\x01\x00"*int(seconds*24000))
            paths.append(path)
        originals=[p.read_bytes() for p in paths]
        (root/"script.json").write_text(json.dumps(media.FIXTURE))
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
        for i,name in enumerate(["script"]+[f"narration {n}" for n in range(1,5)]):
            self.store.step(rid,name,i,"gemini",10)
            self.store.dispatch(rid,name)
            self.store.transition(rid,name,"done",artifact="script.json" if not i else f"voice-{i}.wav")
        self.store.hold(rid,"Earlier timeline rejected the duration.")
        self.store.resume(rid)
        probed=[]
        class Adapter:
            enabled=True
            def script(self,*_): raise AssertionError("Saved script must not be bought again.")
            def narrate(self,*_,**__): raise AssertionError("Saved speech must not be bought again.")
            def submit(self,shot):
                probed.append(shot)
                return "ready_receipt"
            def poll(self,receipt):
                return {"status":"completed"}
            def download(self,p,result):
                media.fixture_clip(p,probed[-1])
        engine=Engine(self.store,Adapter(),poll_delay=0)
        for _ in range(20):
            if self.store.view(rid)["state"]!="queued":
                break
            self.assertTrue(engine.tick())
        view=self.store.view(rid)
        self.assertEqual(view["state"],"review",view["public_error"])
        self.assertTrue(all(1<s["pace"]<=1.12 for s in probed))
        self.assertTrue(36*media.FPS<sum(s["frames"] for s in probed)<=40*media.FPS)
        self.assertEqual(view["exposure"],50+sum(s["seconds"]*8 for s in probed))
        self.assertLessEqual(view["exposure"],400)
        self.assertEqual(originals,[p.read_bytes() for p in paths])
        self.assertTrue((root/"video.mp4").exists())
        self.assertEqual((root/"captions.vtt").read_text().count(" --> "),4)

    @unittest.skipUnless(shutil.which("ffmpeg"),"requires FFmpeg")
    def test_short_narration_uses_bounded_slowdown_and_matching_shot_lengths(self):
        root=self.store.root
        for i in range(1,5):
            media.wav_pcm(root/f"voice-{i}.wav",b"\x01\x00"*134400)
        out=media.edit_manifest(media.FIXTURE,root,flexible=True)
        self.assertTrue(22*media.FPS<=sum(s["frames"] for s in out)<=25*media.FPS)
        self.assertTrue(all(.90<=s["pace"]<1 and s["seconds"]==((s["frames"]+29)//30) for s in out))

    def test_guarded_http_and_media_ranges(self):
        studio=Studio(self.store,"Long example passphrase, only for this test")
        auth="Basic "+base64.b64encode(b"owner:Long example passphrase, only for this test").decode()
        def hit(path,method="GET",data=None,headers=None,token=auth):
            env={}
            setup_testing_defaults(env)
            payload=json.dumps(data).encode()
            env.update({"PATH_INFO":path,"REQUEST_METHOD":method,"HTTP_AUTHORIZATION":token,
                        "CONTENT_TYPE":"application/json","CONTENT_LENGTH":str(len(payload)),"wsgi.input":BytesIO(payload)})
            env.update(headers or {})
            meta=[]
            result=b"".join(studio(env,lambda code,fields:meta.extend([code,dict(fields)])))
            return *meta,result
        self.assertIn("401",hit("/api/runs",token="")[0])
        self.assertIn("403",hit("/api/runs",method="POST",data={})[0])
        live_request={"mode":"live","confirmed":True,"topic":"Planetary rings","voice":"Kore",
                      "cap":550,"request_id":str(uuid.uuid4())}
        self.assertIn("409",hit("/api/runs",method="POST",data=live_request,
                                headers={"HTTP_X_CUTLINE_INTENT":"studio"})[0])
        rid=self.create("fixture")
        path = f"/api/runs/{rid}/video"
        work=self.store.root/rid
        work.mkdir()
        (work/"video.mp4").write_bytes(b"123456789")
        self.assertIn("404",hit(path)[0])
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='review' WHERE id=?",(rid,))
        status,headers,body=hit(path,headers={"HTTP_RANGE":"bytes=-3"})
        self.assertIn("206",status)
        self.assertEqual(headers["Content-Range"],"bytes 6-8/9")
        self.assertEqual(body,b"789")
        self.assertIn("416",hit(path,headers={"HTTP_RANGE":"bytes=20-"})[0])

    def test_distinct_pages_and_library_are_private_and_settings_never_echo_key(self):
        finished=self.create("fixture")
        queued=self.create("fixture")
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='review' WHERE id=?",(finished,))
        studio=Studio(self.store,"test-password")
        auth="Basic "+base64.b64encode(b"owner:test-password").decode()
        def get(path,login=True):
            env={"PATH_INFO":path,"REQUEST_METHOD":"GET"}
            if login:
                env["HTTP_AUTHORIZATION"]=auth
            status=[]
            return b"".join(studio(env,lambda state,_:status.append(state))),status
        for route, marker in (("/",b'id="furnace-mascot"'),("/create",b'id="new"'),("/runs",b'id="runs"'),
                             (f"/runs/{finished}",b'id="run-detail"'),
                             ("/library",b'id="library"'),("/settings",b'id="key-status"')):
            with self.subTest(route=route):
                self.assertEqual(get(route,False)[1],["401 Unauthorized"])
                body,status=get(route)
                self.assertEqual(status,["200 OK"])
                self.assertIn(marker,body)
                self.assertEqual(body.count(b'aria-current="page"'),1)
        data=json.loads(get("/api/library")[0])
        self.assertEqual([x["id"] for x in data["runs"]],[finished])
        self.assertNotIn(queued,str(data))
        self.assertEqual(get("/api/settings",False)[1],["401 Unauthorized"])
        with patch.dict("os.environ",{"CUTLINE_GEMINI_KEY":"not-for-the-browser"}):
            body,status=get("/api/settings")
        self.assertEqual(status,["200 OK"])
        self.assertNotIn(b"not-for-the-browser",body)
        self.assertTrue(json.loads(body)["key_configured"])

    def test_unauthenticated_paused_studio_preserves_hold_when_resume_clicked(self):
        rid=self.create()
        self.running(rid)
        self.store.hold(rid,"Gemini billing blocked the request.")
        studio=Studio(self.store,None)
        studio.live=type("Offline",(),{"enabled":False,"deployment_enabled":False})()
        env={"PATH_INFO":f"/api/runs/{rid}/resume","REQUEST_METHOD":"POST","HTTP_X_CUTLINE_INTENT":"studio",
             "CONTENT_TYPE":"application/json","CONTENT_LENGTH":"2","wsgi.input":BytesIO(b"{}")}
        observed=[]
        body=b"".join(studio(env,lambda status,_:observed.append(status)))
        self.assertEqual(observed,["409 Conflict"])
        self.assertIn(b"Sign in to recover this saved run",body)
        self.assertEqual(self.store.view(rid)["public_error"],"Gemini billing blocked the request.")

    @unittest.skipUnless(shutil.which("ffmpeg"),"requires FFmpeg")
    def test_complete_real_local_render_reaches_review_then_approve(self):
        rid=self.create("fixture")
        engine=Engine(self.store)
        self.assertTrue(engine.tick())
        view=self.store.view(rid)
        self.assertEqual(view["state"],"review",view["public_error"])
        self.assertEqual(view["exposure"],0)
        self.assertEqual(len(view["steps"]),11)
        root=self.store.root/rid
        with self.store.tx(False) as cx:
            manifest=json.loads(cx.execute("SELECT manifest FROM runs WHERE id=?",(rid,)).fetchone()[0])
        stream=media.probe(root/"video.mp4")["streams"][0]
        self.assertEqual(int(stream["nb_frames"]),sum(s["frames"] for s in manifest))
        self.assertIn("WEBVTT",(root/"captions.vtt").read_text())
        studio=Studio(self.store,None)
        env={"PATH_INFO":f"/api/runs/{rid}/approve","REQUEST_METHOD":"POST","HTTP_X_CUTLINE_INTENT":"studio",
             "CONTENT_TYPE":"application/json","CONTENT_LENGTH":"2","wsgi.input":BytesIO(b"{}")}
        self.assertEqual(b"".join(studio(env,lambda *_:None)),b'{"ok": true}')
        self.assertEqual(self.store.view(rid)["state"],"approved")


if __name__=="__main__":
    unittest.main()


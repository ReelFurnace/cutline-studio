import base64
import io
import json
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import wave
from unittest.mock import patch
from urllib.error import HTTPError

from cutline import media, providers
from cutline.db import Conflict, NARRATION_FORMAT_FAILURE, SCRIPT_BILLING_REASON, SCRIPT_CONTINUITY_FAILURE, SCRIPT_FIELD_FAILURES, SCRIPT_TOKEN_LIMIT, Store
from cutline.engine import Engine
from cutline.server import Studio


class ProviderContracts(unittest.TestCase):
    def test_http_400_is_distinct_from_timeout_and_does_not_echo_body(self):
        err=HTTPError("https://example.invalid",400,"sensitive header",{},io.BytesIO(b"sensitive provider body"))
        with patch("cutline.providers.build_opener") as opener:
            opener.return_value.open.side_effect=err
            with self.assertRaisesRegex(providers.DefiniteRejection,"HTTP 400") as ctx:
                providers.body("https://example.invalid",{"prompt":"test"})
            self.assertNotIn("sensitive",str(ctx.exception))
            opener.return_value.open.side_effect=IncompleteRead(b"private incomplete response")
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.body("https://example.invalid",{"prompt":"test"})
            self.assertNotIsInstance(ctx.exception,providers.DefiniteRejection)
            self.assertNotIn("private",str(ctx.exception))

    def test_gemini_motion_uses_one_key_and_a_restartable_720p_receipt(self):
        live=providers.Live()
        live.google="fixture-key"
        receipt="fixture_interaction"
        output={"id":receipt,"status":"completed","steps":[{"type":"model_output","content":[
            {"type":"video","mime_type":"video/mp4","data":base64.b64encode(b"fixture mp4 bytes").decode()}
        ]}]}
        with patch("cutline.providers.json_body",side_effect=[{"id":receipt},output]) as http, TemporaryDirectory() as d:
            got=live.submit({"model":providers.VIDEO_MODEL,"prompt":"An ocean wave","seconds":9})
            self.assertEqual(got,receipt)
            path=Path(d)/"shot.mp4"
            live.download(path,live.poll(got))
            self.assertEqual(path.read_bytes(),b"fixture mp4 bytes")
            post,get=http.call_args_list
            self.assertEqual(post.args[0],providers.GOOGLE_INTERACTIONS)
            self.assertEqual(post.args[1]["response_format"],{"type":"video","duration":"9s","aspect_ratio":"9:16",
                             "resolution":"720p","delivery":"uri"})
            self.assertTrue(post.args[1]["background"] and post.args[1]["store"])
            self.assertEqual(post.args[2],{"x-goog-api-key":"fixture-key"})
            self.assertEqual(get.args[0],providers.GOOGLE_INTERACTIONS+"/"+receipt)
            self.assertEqual(get.kwargs["headers"],post.args[2])

    def test_video_file_uses_canonical_google_download_and_refuses_foreign_uri(self):
        video={"type":"video","mime_type":"video/mp4","uri":"https://not-google.invalid/v1beta/files/abc123:download"}
        result={"steps":[{"type":"model_output","content":[video]}]}
        with TemporaryDirectory() as d, patch("cutline.providers.body") as download, \
             patch("cutline.providers.json_body",return_value={"state":"ACTIVE"}) as metadata:
            live=providers.Live()
            path=Path(d)/"clip"
            with self.assertRaises(providers.InvalidOutput):
                live.download(path,result)
            metadata.assert_not_called()
            download.assert_not_called()
            video["uri"]="https://generativelanguage.googleapis.com/v1beta/files/abc123:download?alt=media"
            download.return_value=b"fixture mp4 bytes"
            live.download(path,result)
            self.assertEqual(path.read_bytes(),b"fixture mp4 bytes")
            self.assertEqual(metadata.call_args.args[0],"https://generativelanguage.googleapis.com/v1beta/files/abc123")
            self.assertEqual(download.call_args.args[0],metadata.call_args.args[0]+":download?alt=media")

    def test_completed_interaction_waits_for_same_processing_file(self):
        receipt="known_receipt"
        video={"type":"video","mime_type":"video/mp4","uri":"https://generativelanguage.googleapis.com/v1beta/files/abc123:download"}
        response={"id":receipt,"status":"completed","steps":[{"type":"model_output","content":[video]}]}
        with TemporaryDirectory() as d:
            store=Store(d)
            rid=store.create("Why rainbows are circular","Charon","live",400)
            work=store.root/rid
            work.mkdir()
            with store.tx() as cx:
                cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
            with patch("cutline.providers.json_body",side_effect=[
               {"id":receipt},response,{"state":"PROCESSING"},response,{"state":"ACTIVE"},
            ]) as http, patch("cutline.providers.body",return_value=b"fixture mp4 bytes"):
                Engine(store,live=providers.Live(key="fixture-provider-key"),poll_delay=0).stage({"id":rid},work,"shot 1",11,"shot-1.mp4",None,
                    provider=providers.VIDEO_PROVIDER,ceiling=56,
                    shot={"model":providers.VIDEO_MODEL,"prompt":"A rainbow","seconds":7})
            self.assertEqual(sum(len(c.args)>1 for c in http.call_args_list),1)
            self.assertEqual(store.view(rid)["exposure"],56)
            self.assertEqual(store.view(rid)["steps"][0]["state"],"done")

    def test_cutover_keeps_legacy_receipt_and_budget_without_contacting_any_provider(self):
        with TemporaryDirectory() as d:
            store=Store(d)
            rid=store.create("Why rainbows are circular","Charon","live",400)
            with store.tx() as cx:
                cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
            store.step(rid,"shot 4",14,"xai",80)
            store.dispatch(rid,"shot 4")
            store.transition(rid,"shot 4","accepted",receipt="existing-receipt")
            store.hold(rid,"Legacy provider access restricted.")
            with patch("cutline.providers.body") as http:
                with self.assertRaisesRegex(Conflict,"retired video provider"):
                    store.resume(rid)
                with self.assertRaisesRegex(Conflict,"retired video provider"):
                    store.replace_rejected(rid,80)
                http.assert_not_called()
            view=store.view(rid)
            self.assertTrue(view["retired_provider"])
            self.assertNotIn("replacement",view)
            self.assertEqual(view["exposure"],80)
            with store.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT state,request_id FROM steps").fetchone()[:],("accepted","existing-receipt"))

    def test_gemini_structured_response_is_converted_to_render_contract(self):
        text=json.dumps({
            "continuity":{"subject":"A ribbon of sunlight","world":"The solar system","style":"Orbital documentary"},
            "beats":[{"narration":n,"action":v,"end_state":f"Sunlight reaches mark {i}"}
                     for i,(n,v) in enumerate(media.FIXTURE,1)],
        })
        response={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":"ignored thought","thought":True},{"text":text}]}}]}
        with TemporaryDirectory() as d, patch("cutline.providers.json_body",return_value=response) as call:
            p=Path(d)/"script.json"
            providers.Live().script(p,"test brief")
            beats=media.read_plan(p)
            self.assertEqual([n for n,_ in beats],[n for n,_ in media.FIXTURE])
            self.assertTrue(all("Subject: A ribbon of sunlight" in prompt for _,prompt in beats))
            request=call.call_args.args[1]
            config=request["generationConfig"]
            self.assertIn("/gemini-3.8-flash:generateContent",call.call_args.args[0])
            self.assertEqual(config["thinkingConfig"],{"thinkingLevel":"LOW"})
            self.assertEqual(config["maxOutputTokens"],10_240)
            self.assertEqual(config["responseMimeType"],"application/json")
            schema=config["responseJsonSchema"]
            self.assertEqual(schema["properties"]["beats"]["minItems"],4)
            self.assertIn("continuity",schema["required"])
            call.assert_called_once()

    def test_truncated_gemini_output_reports_provider_finish_reason(self):
        response={"candidates":[{"finishReason":"MAX_TOKENS","content":{"parts":[{"text":"partial private output"}]}}]}
        with TemporaryDirectory() as d, patch("cutline.providers.json_body",return_value=response) as call:
            p=Path(d)/"script.json"
            with self.assertRaisesRegex(providers.InvalidOutput,"MAX_TOKENS") as error:
                providers.Live().script(p,"test brief")
            self.assertNotIn("partial private output",str(error.exception))
            self.assertFalse(p.exists())
            call.assert_called_once()

    def test_gemini_default_unary_wav_and_raw_pcm_normalize_to_same_speech(self):
        pcm=bytes((2,0,3,0))*24_000
        with TemporaryDirectory() as d:
            source=Path(d)/"fixture.wav"
            media.wav_pcm(source,pcm)
            for mime,payload in (("audio/wav",source.read_bytes()),("audio/l16;codec=pcm;rate=24000",pcm)):
                with self.subTest(mime=mime):
                    response={"status":"completed","steps":[{"type":"model_output","content":[{"type":"audio",
                        "mime_type":mime,"data":base64.b64encode(payload).decode(),
                    }]}]}
                    p=Path(d)/"normalized.wav"
                    with patch("cutline.providers.json_body",return_value=response) as call:
                        providers.Live().narrate(p,"Fixture narration","Aoede")
                    url,config,_=call.call_args.args
                    self.assertEqual(url,providers.GOOGLE_INTERACTIONS)
                    spoken=config["input"][0]["content"][0]
                    self.assertEqual(spoken["text"],"Fixture narration")
                    self.assertEqual(spoken["annotations"][0]["type"],"speech_metadata")
                    self.assertEqual(config["generation_config"]["speech_config"],[{"voice":"Aoede"}])
                    self.assertIs(config["store"],False)
                    with wave.open(str(p),"rb") as output:
                        self.assertEqual((output.getframerate(),output.getnchannels(),output.getsampwidth()),(24000,1,2))
                        self.assertEqual(output.readframes(output.getnframes()),pcm)

    def test_malformed_or_mislabeled_audio_never_emits_a_saved_artifact(self):
        with TemporaryDirectory() as d:
            d=Path(d)
            source=d/"fixture.wav"
            media.wav_pcm(source,b"\0"*48000)
            wave_bytes=source.read_bytes()
            for mime,payload in (
                ("audio/wav",wave_bytes[:-2]),("audio/l16;rate=16000",b"\0"*48000),
                ("audio/l16;rate=24000",wave_bytes),("audio/mp3",b"\0"*48000),
                ("audio/wav",b"\0"*48000),
            ):
                with self.subTest(mime=mime):
                    response={"status":"completed","steps":[{"type":"model_output","content":[{"type":"audio",
                        "mime_type":mime,"data":base64.b64encode(payload).decode(),
                    }]}]}
                    target=d/"out.wav"
                    with patch("cutline.providers.json_body",return_value=response), self.assertRaises(providers.InvalidOutput):
                        providers.Live().narrate(target,"Fixture narration","Aoede")
                    self.assertFalse(target.exists())

    def test_long_interaction_audio_is_stopped_before_saving_next_beat(self):
        pcm=b"\0"*(24_000*2*24)
        with TemporaryDirectory() as d:
            d=Path(d)
            p=d/"source.wav"
            media.wav_pcm(p,pcm)
            response={"status":"completed","steps":[{"type":"model_output","content":[{"type":"audio",
                "data":base64.b64encode(p.read_bytes()).decode(),"mime_type":"audio/wav",
            }]}]}
            store=Store(d/"store")
            rid=store.create("Why snow is quiet","Aoede","live",400)
            work=store.root/rid
            work.mkdir()
            with store.tx() as cx:
                cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
            with patch("cutline.providers.json_body",return_value=response), self.assertRaisesRegex(providers.InvalidOutput,"outside"):
                Engine(store).stage({"id":rid},work,"narration 1",1,"voice-1.wav",lambda path:providers.Live().narrate(path,"Fixture narration","Aoede"),
                    provider="gemini",ceiling=10)
            self.assertFalse((work/"voice-1.wav").exists())
            self.assertEqual(store.view(rid)["steps"][0]["state"],"rejected")

    def test_gemini_definite_response_retains_exposure_and_cannot_auto_retry(self):
        for error in (providers.DefiniteRejection("HTTP 429: provider quota or rate limit was reached."),
                      providers.InvalidOutput("Gemini did not complete generation (MAX_TOKENS).")):
            with self.subTest(error=error), TemporaryDirectory() as d:
                store=Store(d)
                rid=store.create("Why tides change","Kore","live",550)
                path=store.root/rid
                path.mkdir()
                with store.tx() as cx:
                    cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
                def failed(_):
                    raise error
                with self.assertRaises(type(error)):
                    Engine(store).stage({"id":rid},path,"script",0,"script.json",failed,provider="gemini",ceiling=10)
                store.hold(rid,str(error))
                view=store.view(rid)
                self.assertEqual(view["steps"][0]["state"],"rejected")
                self.assertEqual(view["exposure"],10)
                self.assertEqual(view["public_error"],str(error))
                with self.assertRaises(Conflict):
                    store.resume(rid)
                with self.assertRaises(Conflict):
                    store.replace_rejected(rid,10)

    def test_historical_output_failure_can_retry_once_without_losing_exposure(self):
        for reason in (SCRIPT_TOKEN_LIMIT, SCRIPT_CONTINUITY_FAILURE, SCRIPT_FIELD_FAILURES["action"]):
            with self.subTest(reason=reason), TemporaryDirectory() as d:
                store=Store(d)
                rid=store.create("Why tides change","Kore","live",550)
                path=store.root/rid
                path.mkdir()
                def start():
                    with store.tx() as cx:
                        cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
                def fail(_):
                    raise providers.InvalidOutput(reason)
                def attempt():
                    with self.assertRaises(providers.InvalidOutput):
                        Engine(store).stage({"id":rid},path,"script",0,"script.json",fail,provider="gemini",ceiling=10)
                    store.hold(rid,reason)
                start()
                attempt()
                self.assertEqual(store.view(rid)["replacement"],{"name":"script","ceiling":10,"kind":"script_output"})
                with self.assertRaises(Conflict):
                    store.resume(rid)
                with self.assertRaises(Conflict):
                    store.replace_rejected(rid,10,kind="script_billing")
                store.replace_rejected(rid,10,kind="script_output")
                self.assertEqual(store.view(rid)["cap"],550)
                self.assertEqual(store.view(rid)["exposure"],10)
                start()
                attempt()
                self.assertEqual(store.view(rid)["exposure"],20)
                self.assertNotIn("replacement",store.view(rid))
                with self.assertRaises(Conflict):
                    store.replace_rejected(rid,10,kind="script_output")

    def test_script_safety_refusal_is_not_eligible_for_paid_retry(self):
        with TemporaryDirectory() as d:
            store=Store(d)
            rid=store.create("Fixture","Kore","live",400)
            with store.tx() as cx:
                cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
            store.step(rid,"script",0,"gemini",10)
            store.dispatch(rid,"script")
            reason="Gemini did not complete generation (SAFETY)."
            store.transition(rid,"script","rejected",reason=reason)
            store.hold(rid,reason)
            self.assertNotIn("replacement",store.view(rid))

    def test_narration_line_wrap_is_normalized_without_another_call(self):
        text=json.dumps({
            "continuity":{"subject":"A ribbon   of sunlight","world":"The solar system","style":"Orbital documentary"},
            "beats":[{"narration":n.replace(" ", "\n", 1),"action":v.replace(" ", "\t", 1),"end_state":f"Sunlight reaches mark {i}"}
                     for i,(n,v) in enumerate(media.FIXTURE,1)],
        })
        response={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":text}]}}]}
        with TemporaryDirectory() as d, patch("cutline.providers.json_body",return_value=response) as call:
            p=Path(d)/"script.json"
            providers.Live().script(p,"test brief")
            saved = media.read_plan(p)
            self.assertEqual([n for n,_ in saved],[n for n,_ in media.FIXTURE])
            self.assertTrue(all("Subject: A ribbon of sunlight" in prompt for _,prompt in saved))
            self.assertTrue(all(action in prompt for (_,action),(_,prompt) in zip(media.FIXTURE,saved)))
            call.assert_called_once()

    def test_storyboard_contract_is_visible_to_gemini(self):
        cfg=providers.SCRIPT_SCHEMA
        beats=cfg["properties"]["beats"]
        self.assertEqual((beats["minItems"],beats["maxItems"]),(4,4))
        narration=beats["items"]["properties"]["narration"]["description"]
        self.assertIn(f"{media.MIN_NARRATION_CHARS}–{media.MAX_NARRATION_CHARS}",narration)
        self.assertIn(narration,providers.SCRIPT_DIRECTION)
        for limits,properties in (
            (providers.VISUAL_ANCHOR_LIMITS,cfg["properties"]["continuity"]["properties"]),
            (providers.SHOT_FIELD_LIMITS,beats["items"]["properties"]),
        ):
            for field,limit in limits.items():
                self.assertIn(f"Up to {limit} characters",properties[field]["description"])

    def test_rogue_plan_keeps_one_planet_and_four_distinct_actions(self):
        subject="One frozen blue rogue planet with a pale, cracked ice shell"
        beats=[
            ("A planet can drift between stars without orbiting one. Astronomers call it a rogue planet.",
             "A wide shot follows the frozen world across a dark star field.", "A faint blue rim traces the planet."),
            ("Without nearby starlight, the surface can freeze, even while the rocky interior releases a little heat.",
             "The view moves toward the same shell and reveals thin cracks in the blue ice.", "A crack reaches a darker layer."),
            ("A thick ice shell could trap some internal heat, but whether this particular world has water is unknown.",
             "A cutaway reveals layers beneath that same crack without showing an ocean as fact.", "The pale shell closes back over the cutaway."),
            ("A passing rogue planet can betray its presence by briefly bending light from a more distant star.",
             "The camera pulls back as background starlight briefly brightens beside the same blue rim.", "The rim returns to darkness."),
        ]
        plan={"continuity":{"subject":subject,"world":"Dark interstellar space","style":"Scientific documentary"},
              "beats":[dict(zip(("narration","action","end_state"),beat)) for beat in beats]}
        response={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(plan)}]}}]}
        with TemporaryDirectory() as d, patch("cutline.providers.json_body",return_value=response) as call:
            path=Path(d)/"script.json"
            providers.Live().script(path,"Explain a rogue planet without presenting speculation as fact.")
            saved=media.read_plan(path)
        self.assertEqual([n for n,_ in saved],[n for n,_,_ in beats])
        for i,(_,prompt) in enumerate(saved):
            self.assertIn(subject,prompt)
            self.assertIn(beats[i][1],prompt)
            if i:
                self.assertIn(f"preceding shot (framing may change): {beats[i-1][2]}",prompt)
        call.assert_called_once()

    def test_rogue_plan_reports_invalid_field_without_leaking_model_text(self):
        for field,value in (("narration","Too short"),("action","sentinel " * 30),("end_state","bad\x00frame")):
            with self.subTest(field=field), TemporaryDirectory() as d:
                plan={
                    "continuity":{"subject":"A frozen rogue planet","world":"Interstellar space","style":"Scientific documentary"},
                    "beats":[{"narration":n,"action":v,"end_state":"The frozen planet drifts right."}
                             for n,v in media.FIXTURE],
                }
                plan["beats"][1][field]=value
                response={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(plan)}]}}]}
                path=Path(d)/"script.json"
                with patch("cutline.providers.json_body",return_value=response) as call:
                    with self.assertRaises(providers.InvalidOutput) as caught:
                        providers.Live().script(path,"Rogue Planet fixture")
                self.assertEqual(str(caught.exception),SCRIPT_FIELD_FAILURES[field])
                self.assertFalse(path.exists())
                call.assert_called_once()

    def test_billing_rejected_script_can_retry_once_with_confirmation_and_ledger(self):
        with TemporaryDirectory() as d, patch.dict("os.environ",{"CUTLINE_ENABLE_LIVE":"1"}):
            store=Store(d)
            rid=store.create("Why the Geminids come from an asteroid","Charon","live",400)
            work=store.root/rid
            work.mkdir()
            studio=Studio(store,"temporary-fixture-password")
            engine=Engine(store)
            def start():
                with store.tx() as cx:
                    cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
            def billing_refusal(_):
                return providers.body("https://example.invalid",{"prompt":"test"})
            def replace(payload,authenticated=True):
                raw=json.dumps(payload).encode()
                headers={"REQUEST_METHOD":"POST","PATH_INFO":f"/api/runs/{rid}/replace",
                         "CONTENT_TYPE":"application/json","CONTENT_LENGTH":str(len(raw)),
                         "HTTP_X_CUTLINE_INTENT":"studio","HTTP_X_CUTLINE_WORKSPACE":"default",
                         "wsgi.input":io.BytesIO(raw)}
                if authenticated:
                    headers["HTTP_AUTHORIZATION"]=studio.credential
                codes=[]
                b"".join(studio(headers,lambda status,_:codes.append(int(status.split()[0]))))
                return codes[0]
            quote={"kind":"script_billing","ceiling":10,"confirmed":True}
            start()
            with patch("cutline.providers.build_opener") as opener:
                opener.return_value.open.side_effect=HTTPError("https://example.invalid",402,"hidden",{},
                                                              io.BytesIO(b"do not disclose"))
                with self.assertRaises(providers.DefiniteRejection) as err:
                    engine.stage({"id":rid},work,"script",0,"script.json",billing_refusal,provider="gemini",ceiling=10)
                self.assertEqual(str(err.exception),SCRIPT_BILLING_REASON)
                store.hold(rid,str(err.exception))
                self.assertEqual(store.view(rid)["replacement"],{"name":"script","ceiling":10,"kind":"script_billing"})
                with self.assertRaises(Conflict):
                    store.resume(rid)
                self.assertEqual(replace(quote,False),401)
                self.assertEqual(replace({**quote,"confirmed":False}),409)
                self.assertEqual(replace({**quote,"kind":None}),409)
                self.assertEqual(replace({**quote,"ceiling":11}),409)
                # Original exposure still consumes the run cap, so no overspend at approval.
                with store.tx() as cx:
                    cx.execute("UPDATE runs SET cap=19 WHERE id=?",(rid,))
                self.assertEqual(replace(quote),409)
                self.assertEqual(store.view(rid)["state"],"hold")
                opener.return_value.open.assert_called_once()
                with store.tx() as cx:
                    cx.execute("UPDATE runs SET cap=400 WHERE id=?",(rid,))
                self.assertEqual(replace(quote),200)
                self.assertEqual(replace(quote),409)
                self.assertEqual(store.view(rid)["exposure"],10)
                self.assertEqual(store.view(rid)["steps"][0]["state"],"ready")
                opener.return_value.open.assert_called_once()
                start()
                opener.return_value.open.side_effect=HTTPError("https://example.invalid",402,"hidden",{},
                                                              io.BytesIO(b"do not disclose"))
                with self.assertRaises(providers.DefiniteRejection):
                    engine.stage({"id":rid},work,"script",0,"script.json",billing_refusal,provider="gemini",ceiling=10)
                store.hold(rid,SCRIPT_BILLING_REASON)
                self.assertEqual(store.view(rid)["exposure"],20)
                self.assertNotIn("replacement",store.view(rid))
                self.assertEqual(replace(quote),409)
                self.assertEqual(opener.return_value.open.call_count,2)

    def test_one_explicit_narration_replacement_preserves_saved_script_and_both_exposures(self):
        with TemporaryDirectory() as d:
            store=Store(d)
            rid=store.create("Why snow is quiet","Aoede","live",400)
            work=store.root/rid
            work.mkdir()
            def start():
                with store.tx() as cx:
                    cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
            start()
            engine=Engine(store)
            engine.stage({"id":rid},work,"script",0,"script.json",
                lambda dest:dest.write_text(json.dumps(media.FIXTURE)),provider="gemini",ceiling=10)
            def bad(_):
                raise providers.InvalidOutput(NARRATION_FORMAT_FAILURE)
            with self.assertRaises(providers.InvalidOutput):
                engine.stage({"id":rid},work,"narration 1",1,"voice-1.wav",bad,provider="gemini",ceiling=10)
            store.hold(rid,NARRATION_FORMAT_FAILURE)
            self.assertEqual(store.view(rid)["replacement"],{"name":"narration 1","ceiling":10})
            with self.assertRaises(Conflict):
                store.resume(rid)
            store.replace_rejected(rid,10)
            self.assertEqual(store.view(rid)["exposure"],20)
            start()
            engine.stage({"id":rid},work,"script",0,"script.json",lambda _:self.fail("Saved script repurchased"),
                         provider="gemini",ceiling=10)
            with self.assertRaises(providers.InvalidOutput):
                engine.stage({"id":rid},work,"narration 1",1,"voice-1.wav",bad,provider="gemini",ceiling=10)
            store.hold(rid,NARRATION_FORMAT_FAILURE)
            self.assertEqual(store.view(rid)["exposure"],30)
            self.assertNotIn("replacement",store.view(rid))
            with self.assertRaises(Conflict):
                store.replace_rejected(rid,10)


if __name__=="__main__":
    unittest.main()


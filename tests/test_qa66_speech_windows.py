"""Deterministic collector criteria, not native speech evidence."""
from array import array
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request
from io import BytesIO, StringIO
from contextlib import ExitStack, redirect_stdout
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from threading import Event

from tools import qa66_speech_probe as probe


class BrowserStartupTests(unittest.TestCase):
    """Transport readiness is not speech or app evidence; all inputs are local fakes."""
    valid = {"sessionId":"opaque-fixture","capabilities":{"browserVersion":"158.fixture"}}

    def test_only_status_is_polled_and_launch_uses_one_longer_request(self):
        driver = Mock(); driver.poll.return_value = None
        responses = iter([ConnectionRefusedError(),{"ready":False},{"ready":True},self.valid])
        calls = []
        def wd(path,data=None,*,timeout):
            calls.append((path,data,timeout))
            response=next(responses)
            if isinstance(response,Exception):raise response
            return response
        with redirect_stdout(StringIO()) as diag:
            result=probe.start_chrome_session(wd,driver,{"capabilities":{}})
        self.assertIs(result,self.valid)
        self.assertEqual([x[0] for x in calls],["/status"]*3+["/session"])
        self.assertTrue(all(x[1] is None and 0<x[2]<=.5 for x in calls[:3]))
        self.assertEqual(calls[-1][1:],({"capabilities":{}},30))
        self.assertIn('"session_attempts": 1',diag.getvalue())
        self.assertNotIn("opaque-fixture",diag.getvalue())

    def test_driver_exit_or_status_deadline_never_requests_session(self):
        with self.subTest("exit"):
            driver=Mock(); driver.poll.return_value=1; wd=Mock()
            with self.assertRaisesRegex(RuntimeError,"exited"):
                probe.start_chrome_session(wd,driver,{})
            wd.assert_not_called()
        with self.subTest("busy"):
            driver=Mock(); driver.poll.return_value=None; wd=Mock(return_value={"ready":False})
            with self.assertRaisesRegex(RuntimeError,"readiness timed out"):
                probe.start_chrome_session(wd,driver,{},ready_seconds=.05)
            self.assertTrue(wd.called)
            self.assertTrue(all(c.args==("/status",) for c in wd.call_args_list))

    def test_global_deadline_during_readiness_is_not_converted_to_another_attempt(self):
        driver=Mock();driver.poll.return_value=None
        wd=Mock(side_effect=TimeoutError("global deadline"))
        with self.assertRaisesRegex(TimeoutError,"global deadline"):
            probe.start_chrome_session(wd,driver,{})
        self.assertEqual([c.args for c in wd.call_args_list],[("/status",)])

    def test_single_uncertain_request_never_retried_even_if_response_arrives_later(self):
        driver=Mock(); driver.poll.return_value=None
        arrived, release, ended=Event(),Event(),Event()
        calls=[]
        def wd(path,data=None,*,timeout):
            calls.append(path)
            if path=="/status":return {"ready":True}
            arrived.set();release.wait(3);ended.set()
            return self.valid
        try:
            with redirect_stdout(StringIO()) as diag,self.assertRaisesRegex(RuntimeError,"without retry"):
                probe.start_chrome_session(wd,driver,{},launch_seconds=.15)
            self.assertIn('"result": "deadline"',diag.getvalue())
            self.assertTrue(arrived.is_set())
        finally:
            release.set()
        self.assertTrue(ended.wait(1))
        self.assertEqual(calls,["/status","/session"])

    def test_malformed_or_failed_session_stops_before_any_app_or_retry(self):
        for response in (None,{},{"sessionId":"id"},{"sessionId":"id","capabilities":{"browserVersion":""}},
                         {"sessionId":"","capabilities":{"browserVersion":"158"}},TimeoutError("private fixture")):
            with self.subTest(kind=type(response).__name__):
                driver=Mock();driver.poll.return_value=None
                wd=Mock(side_effect=[{"ready":True},response])
                with redirect_stdout(StringIO()) as diag,self.assertRaisesRegex(RuntimeError,"without retry"):
                    probe.start_chrome_session(wd,driver,{})
                self.assertEqual([c.args[0] for c in wd.call_args_list],["/status","/session"])
                self.assertNotIn("private fixture",diag.getvalue())

    def test_existing_session_commands_still_have_ten_second_timeout(self):
        opener=Mock()
        with patch.object(opener,"open",return_value=BytesIO(b'{"value":null}')) as opened:
            self.assertIsNone(probe.webdriver_command(opener,1,"/session/fixture",method="DELETE"))
        req,=opened.call_args.args
        self.assertEqual(req.get_method(),"DELETE")
        self.assertEqual(opened.call_args.kwargs,{"timeout":10})


class SpeechWindowTests(unittest.TestCase):
    def test_arm_requires_new_contiguous_quiet_frames(self):
        earlier = bytes(64000)
        self.assertIsNone(probe.fresh_quiet_end(BytesIO(earlier), len(earlier)))
        self.assertIsNone(probe.fresh_quiet_end(BytesIO(earlier+bytes(39998)), len(earlier)))
        self.assertIsNone(probe.fresh_quiet_end(BytesIO(earlier+bytes(40001)), len(earlier)))
        expect = len(earlier)+40000
        self.assertEqual(probe.fresh_quiet_end(BytesIO(earlier+bytes(40000)),len(earlier)), expect)

    def test_noise_at_threshold_keeps_arms_closed(self):
        before = array("h", [0])*20000
        for signal in (80, -80):
            before[-1] = signal
            self.assertIsNone(probe.fresh_quiet_end(BytesIO(before.tobytes()),0))
        before[-1] = -79
        self.assertEqual(probe.fresh_quiet_end(BytesIO(before.tobytes()),0),40000)

    def test_final_quiet_must_advance_after_match(self):
        prefix = array("h",[200])*16001 + array("h",[0])*16001
        self.assertFalse(probe.complete_tail(prefix,len(prefix),20))  # stopped before fresh tail
        fresh = prefix+array("h",[0])*16000
        self.assertFalse(probe.complete_tail(fresh,len(prefix),1.249))
        self.assertTrue(probe.complete_tail(fresh,len(prefix),1.25))
        fresh[-1] = 80
        self.assertFalse(probe.complete_tail(fresh,len(prefix),100))

    def test_quiet_final_tail_is_not_evidence_of_spoken_words(self):
        self.assertFalse(probe.complete_tail(array("h",[0])*48000,20000,100))

    def test_failed_setup_never_calls_confirmation(self):
        calls = []
        def fail(out,label,required,trigger,*args,**kw):
            calls.append(label)
            self.assertTrue(kw["control"])
            raise RuntimeError("setup failed")
        with patch.object(probe,"capture",fail), self.assertRaisesRegex(RuntimeError,"setup failed"):
            probe.settings_windows("private","clips",lambda:None,lambda:self.fail("confirmed"),dict,dict,{},0)
        self.assertEqual(calls,["settings-confirm-focus"])

    def test_setup_and_terminal_have_independent_captures_and_no_retry(self):
        events = []
        def capture(out,label,required,trigger,env,sink,*,gui,control=False):
            events.append((out,label,required,control,gui()))
            trigger()
            if not control:
                raise RuntimeError("no terminal speech")
        with patch.object(probe,"capture",capture), self.assertRaisesRegex(RuntimeError,"no terminal speech"):
            probe.settings_windows("private","clips",lambda:events.append("prepare"),lambda:events.append("confirm"),
                                   lambda:{"focus_expected":True},lambda:{"dom_expected":True},{},0)
        self.assertEqual(events,[("private","settings-confirm-focus",[],True,{"focus_expected":True}),
                                 "prepare",("clips","key-removal-live",["Gemini key removed"],False,{"dom_expected":True}),
                                 "confirm"])


class CaptureBoundaryTests(unittest.TestCase):
    """Exercise the real collector loops with a deterministic clock, sink and fresh PCM."""
    def observe(self, *, setup=True, stream="quiet", valid_gui=True, inputs=1,
                required=("Gemini key removed",), after_words="", upstream="sd_espeak-ng",
                challenge=None, pre_words="Gemini key removed", late_words="", partial=False, dead=False, damage=None, domain_lines=(), app_label="key-removal-live"):
        with TemporaryDirectory() as d, ExitStack() as st:
            root=Path(d)
            trace=root/"orca.log"
            trace.write_text("")  # existing log; words before the trigger must not count.
            now=[0.0]; event=[False]; polls=[0]; clicks=[]; fence=[None]; remembered=[None]
            def emit(phrase):
                with trace.open("a") as f: f.write("SPEECH OUTPUT: "+phrase+" ACSS structural\n")
            class Recorder:
                dead=False
                def __init__(self, *args, stdout, **kwargs):
                    self.out=stdout
                    stdout.write(bytes(8000)); stdout.flush()
                def poll(self):
                    if self.dead: return 0
                    if not event[0]:
                        emit(pre_words)
                    else:
                        polls[0]+=1
                        if polls[0]==1 and after_words:
                            emit(after_words)
                            if domain_lines:
                                with trace.open("a") as log:
                                    for line in domain_lines:log.write(line+"\n")
                            if partial:
                                with trace.open("a") as pending: pending.write("pending line")
                        # Damage after a complete unrelated Orca line was already observed.
                        late=damage in ("drain-shrink","drain-regrow")
                        if damage and polls[0]==(165 if late else 5):
                            if damage=="replace":
                                replacement=trace.with_suffix(".next")
                                replacement.write_bytes(trace.read_bytes())
                                replacement.replace(trace)
                            elif damage=="rewrite":
                                with trace.open("r+b") as f:
                                    f.seek(fence[0]); f.write(b"X")
                            else:
                                remembered[0]=trace.read_bytes()
                                with trace.open("r+b") as f: f.truncate(fence[0]+(7 if damage=="above-fence" else 0))
                        if polls[0]==166 and damage=="drain-regrow": trace.write_bytes(remembered[0])
                        if polls[0]==165 and late_words: emit(late_words)
                        if dead and polls[0]==4: return 1
                    if not event[0] or stream!="stalled":
                        loud=event[0] and (stream=="noise" or (stream=="speech" and polls[0]<=15))
                        self.out.write((array("h",[700 if loud else 0])*1600).tobytes()); self.out.flush()
                    return None
                def terminate(self): self.dead=True
                def wait(self, *args, **kwargs): return 0
            st.enter_context(patch.object(probe.sp,"Popen",Recorder))
            def sinks(*args,**kwargs):
                return json.dumps([{"corked":False,"sink":1,"properties":{"application.process.binary":upstream if event[0] else "sd_espeak-ng"}}]
                                  * (inputs if event[0] else 1))
            st.enter_context(patch.object(probe.sp,"check_output",sinks))
            st.enter_context(patch.object(probe.time,"monotonic",lambda:now[0]))
            st.enter_context(patch.object(probe.time,"sleep",lambda dt:now.__setitem__(0,now[0]+dt)))
            def fire(): clicks.append("prepare" if setup else "confirm");event[0]=True;fence[0]=trace.stat().st_size
            label="settings-confirm-focus" if setup else app_label
            if challenge:
                label="orca-polite-control-"+challenge[0]
                required=[challenge[2]]
            text=st.enter_context(redirect_stdout(StringIO()))
            result=None; err=None
            try: result=probe.capture(root,label,[] if setup else list(required),fire,
                                      {"QA66_ORCA_LOG":str(trace)},1,
                                      gui=lambda:{"focus_expected":valid_gui,"status_expected":True},control=setup or bool(challenge))
            except RuntimeError as ex: err=str(ex)
            flags=json.loads(text.getvalue().strip().split("QA66 ",1)[1])
            return result,err,flags,clicks,{p.suffix for p in root.iterdir()}

    def test_preparation_may_be_silent_or_use_different_words(self):
        for mode,words in (("quiet",""),("speech","Unrelated setup wording")):
            with self.subTest(mode=mode):
                result,err,flags,actions,files=self.observe(stream=mode,after_words=words)
                self.assertIsNone(err); self.assertIsNone(result); self.assertEqual(actions,["prepare"])
                self.assertEqual(files,{".log"}); self.assertEqual(flags["purpose"],"setup")
                self.assertTrue(flags["setup_navigation_ready"])
                self.assertEqual(flags["post_navigation_quiet_ms"],1250)
                self.assertGreaterEqual(flags["post_navigation_new_pcm_bytes"],40000)

    def test_setup_rejects_stalled_noise_bad_producers_and_lost_focus(self):
        for kwargs in ({"stream":"stalled"},{"stream":"noise"},{"inputs":2},
                       {"upstream":"other-process"},{"valid_gui":False}):
            with self.subTest(kwargs=kwargs):
                result,err,flags,actions,files=self.observe(**kwargs)
                self.assertIsNotNone(err);self.assertIsNone(result)
                self.assertEqual(actions,["prepare"]); self.assertEqual(files,{".log"})
                self.assertNotIn("post_navigation_quiet_ms",flags)
                if kwargs.get("stream")=="stalled":
                    self.assertEqual(flags["post_navigation_new_pcm_bytes"],0)
                    self.assertLessEqual(flags["post_navigation_wait_ms"],30200)

    def test_pretrigger_words_cannot_qualify_real_terminal_capture(self):
        _,err,flags,actions,files=self.observe(setup=False,stream="speech",after_words="new input field")
        self.assertIsNotNone(err); self.assertEqual(actions,["confirm"]); self.assertEqual(files,{".log"})
        self.assertTrue(flags["routed_speech_stream"] and flags["pcm_has_speech_energy"])
        self.assertTrue(flags["orca_line_seen"]); self.assertFalse(flags["orca_expected"])

    def test_terminal_needs_real_speech_energy_and_completed_quiet_end(self):
        for mode in ("stalled","quiet","noise","speech"):
            with self.subTest(mode=mode):
                result,err,flags,actions,files=self.observe(setup=False,stream=mode,after_words="Gemini key removed")
                self.assertEqual(actions,["confirm"]); self.assertTrue(flags["orca_expected"])
                if mode=="speech":
                    self.assertIsNone(err); self.assertTrue(flags["finished_quiet"])
                    self.assertIn(".wav",files); self.assertEqual(result["scenario"],"key-removal-live")
                else:
                    self.assertIsNotNone(err);self.assertFalse(flags["finished_quiet"]);self.assertNotIn(".wav",files)


    def test_sterile_challenge_requires_its_own_exact_posttrigger_utterance(self):
        a,b=probe.CHALLENGES
        for challenge,actual,passed in ((a,a[2],True),(b,b[2],True),(a,a[2]+"ly",False),(b,a[2],False)):
            with self.subTest(challenge=challenge[0],actual=actual):
                result,err,flags,actions,files=self.observe(setup=False,challenge=challenge,stream="speech",
                                                           pre_words=challenge[2],after_words=actual)
                self.assertEqual(files,{".log"});self.assertIsNone(result)
                self.assertIsNone(err) if passed else self.assertIsNotNone(err)
                self.assertTrue(flags["speech_line_count"]);self.assertGreater(flags["posttrigger_trace_bytes"],0)
                self.assertEqual(flags["orca_expected"],passed)
                self.assertEqual(flags["finished_quiet"],passed)
                if not passed:
                    self.assertTrue(flags["qualified_calibration_miss"])
                    self.assertGreaterEqual(flags["miss_drain_new_pcm_bytes"],40000)

    def test_safety_faults_are_not_rearmable_misses(self):
        a=probe.CHALLENGES[0]
        for kw in ({"inputs":2},{"upstream":"foreign"},{"valid_gui":False},{"stream":"stalled"},
                   {"stream":"noise"},{"stream":"quiet"},{"after_words":""},{"partial":True},
                   {"late_words":a[2]},{"dead":True}):
            opts=dict(setup=False,challenge=a,stream="speech",after_words="other");opts.update(kw)
            with self.subTest(kw=kw):
                _,err,flags,_,files=self.observe(**opts)
                self.assertIsNotNone(err);self.assertNotIn("qualified_calibration_miss",flags)
                self.assertNotIn(".wav",files)

    def test_only_qualified_miss_may_arm_one_distinct_fresh_control(self):
        a,b=probe.CHALLENGES
        for one,two,expected,calls in ((None,None,None,[a]),(RuntimeError("focus"),None,RuntimeError,[a]),
                (probe.PoliteCalibrationMiss(),None,None,[a,b]),
                (probe.PoliteCalibrationMiss(),probe.PoliteCalibrationMiss(),probe.PoliteCalibrationMiss,[a,b])):
            seen=[]
            def attempt(*args):
                seen.append(args)
                err=one if args==a else two
                if err is not None: raise err
            if expected:
                with self.assertRaises(expected):probe.readiness_challenges(attempt)
            else:probe.readiness_challenges(attempt)
            self.assertEqual(seen,calls)
        self.assertNotEqual(a[2],b[2])

    def test_application_children_or_insert_records_are_not_terminal_speech(self):
        for name,kind in (("child_add","object:children-changed:add"),("text_insert","object:text-changed:insert")):
            evidence=["OBJECT EVENT: "+kind+" Gemini key removed.","WEB: Event to be handled as live region",
                      "CHROMIUM: Event is believed to be redundant live region notification",
                      "WEB: Ignoring because live region event not to be handled.",
                      "LIVE REGIONS: messages in queue: 0","WEB: Flushing live region messages","private-unlisted-content"]
            _,err,flags,actions,files=self.observe(setup=False,stream="speech",after_words="New Gemini API key",domain_lines=evidence)
            self.assertIsNotNone(err);self.assertEqual(actions,["confirm"]);self.assertEqual(files,{".log"})
            for key in ("settings_field","terminal_in_non_speech_trace","terminal_on_"+name+"_record","window_"+name,
                        "window_live_handled","window_live_ignored","window_chromium_redundant","window_queue_pumped","window_queue_flushed_after_terminal_record"):
                self.assertGreaterEqual(flags[key+"_first_observed_ms"],0)
            self.assertFalse(flags["orca_expected"]);self.assertNotIn("settings_terminal_first_observed_ms",flags)
            self.assertNotIn("private-unlisted-content",json.dumps(flags))
            self.assertNotIn("qualified_calibration_miss",flags)

    def test_application_trace_coverage_is_fail_closed_without_retry(self):
        for damage in ("replace","above-fence","rewrite"):
            _,err,flags,actions,files=self.observe(setup=False,stream="speech",after_words="Gemini key removed",damage=damage)
            self.assertIn("Uncovered Orca trace",err);self.assertEqual(actions,["confirm"])
            self.assertNotIn("qualified_calibration_miss",flags);self.assertEqual(files,{".log"})

    def test_library_must_speak_both_exact_phrases_not_debug_evidence(self):
        a,b="original Gemini credential for this run is unavailable","restore that saved key version"
        for actual,passed in ((a,False),(b,False),(a+" "+b+"s",False),(a+". "+b,True)):
            res,err,flags,actions,files=self.observe(setup=False,app_label="library-unavailable-reason",
                stream="speech",required=(a,b),after_words=actual,domain_lines=["OBJECT EVENT: object:text-changed:insert "+a+" "+b])
            self.assertEqual(actions,["confirm"]);self.assertEqual(flags["finished_quiet"],passed)
            self.assertEqual(err is None,passed);self.assertEqual(".wav" in files,passed)
            self.assertIn("reason_on_text_insert_record_first_observed_ms",flags);self.assertIn("next_step_on_text_insert_record_first_observed_ms",flags)

    def test_readiness_origin_has_only_one_gated_response_and_no_app_or_credentials(self):
        http=build_opener(ProxyHandler({}))
        def get(req):
            with http.open(req,timeout=3) as response:return response.read()
        for tag,focus,phrase in probe.CHALLENGES:
            with probe.sterile_control(tag,focus,phrase) as (url,armed,release):
                page=get(url)
                self.assertIn(focus.encode(),page);self.assertNotIn(phrase.encode(),page)
                for req in (Request(url+"response",method="POST"),Request(url+"response?bad"),
                            Request(url,headers={"Authorization":"fixture"}),Request(url+"api/providers/key")):
                    with self.assertRaises(HTTPError) as err: get(req)
                    self.assertEqual(err.exception.code,404)
                self.assertFalse(armed.is_set())
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pending=pool.submit(get,url+"response")
                    try:
                        self.assertTrue(armed.wait(2));self.assertFalse(pending.done())
                    finally:release.set()
                    self.assertEqual(pending.result(timeout=3),phrase.encode())
                with self.assertRaises(HTTPError) as err:get(url+"response")
                self.assertEqual(err.exception.code,404)

    def test_same_file_append_history_required_through_last_probe_and_drain(self):
        for damage in ("at-fence","above-fence","drain-shrink","drain-regrow","replace","rewrite"):
            with self.subTest(damage=damage):
                _,err,flags,actions,files=self.observe(setup=False,challenge=probe.CHALLENGES[0],
                                                      stream="speech",after_words="other voice",damage=damage)
                self.assertIn("Uncovered Orca trace",err)
                self.assertTrue(flags["orca_line_seen"])
                self.assertNotIn("qualified_calibration_miss",flags)
                self.assertEqual(actions,["confirm"]);self.assertEqual(files,{".log"})

    def test_private_trace_never_truncates_or_credits_partial_events(self):
        with TemporaryDirectory() as d:
            trace=Path(d)/"trace"
            trace.write_bytes(b"old SPEECH OUTPUT: before")
            with trace.open("rb",buffering=0) as f:
                window=probe.SpeechTrace(trace,f)
                with trace.open("ab") as writer:writer.write(b" danger\nSPEECH OUTPUT: eligible\nincomplete")
                text,n,partial=window.read()
                self.assertEqual(probe.spoken(text),"eligible")
                self.assertNotIn("danger",text);self.assertEqual(partial,len("incomplete"))
                with trace.open("ab") as writer:writer.write(b"x"*2_000_001)
                with self.assertRaisesRegex(RuntimeError,"overflow"):window.read()
                trace.write_bytes(b"")
                with self.assertRaisesRegex(RuntimeError,"truncated"):window.read()


if __name__ == "__main__":
    unittest.main()

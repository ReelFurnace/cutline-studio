"""Opt-in #66 Orca evidence collector. Exit 0 = capture available, not listening acceptance."""
import argparse
from array import array
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess as sp
import sys
import tempfile
import secrets
import signal
import time
from threading import Event, Thread
from wsgiref.simple_server import make_server, WSGIRequestHandler
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.legacy_browser_fixture import running_fixture


def until(fn, seconds=12):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(.1)
    raise RuntimeError("Timed out: " + getattr(fn, "__name__", "fixture observation"))


def words(s):
    return " ".join(re.findall(r"[\w]+", s.lower()))


def spoken(log):
    # Only the actual Orca 46 speech-output channel; accessible names / event traces do not count.
    return words(" ".join(line.split("SPEECH OUTPUT:", 1)[1].split(" ACSS", 1)[0]
                          for line in log.splitlines() if "SPEECH OUTPUT:" in line))



# Only this read-only, separate loopback origin can be tried twice; never the app.
CHALLENGES = (("a","Audio readiness sample","Polite channel calibration complete"),
              ("b","Second readiness sample","Independent channel check finished"))


class PoliteCalibrationMiss(RuntimeError):
    """A healthy, completely observed synthetic challenge, but no target utterance."""


@contextmanager
def sterile_control(tag, focus, phrase):
    if (tag,focus,phrase) not in CHALLENGES:
        raise ValueError("Unknown readiness fixture")
    armed, release, cancelled = Event(), Event(), Event()
    page = (f"<!doctype html><html lang=en><title>Reader health</title><button id=sample>{focus}</button>"
            "<p id=heard role=status aria-live=polite aria-atomic=true></p><script nonce=qa66>"
            "sample.addEventListener('click',async function activate(e){if(!e.isTrusted)return;"
            "sample.removeEventListener('click',activate);"
            "const r=await fetch('response',{cache:'no-store'});if(r.ok)heard.textContent=await r.text()"
            "})</script></html>").encode()
    def serve(req,start):
        path=req["PATH_INFO"]
        status,kind,body="404 Not Found","text/plain",b""
        if req["REQUEST_METHOD"]=="GET" and not req["QUERY_STRING"] and not req.get("HTTP_AUTHORIZATION"):
            if path=="/"+tag+"/":
                status,kind,body="200 OK","text/html; charset=utf-8",page
            elif path=="/"+tag+"/response" and not armed.is_set():
                armed.set()
                # No response can reach the old or new app: separate origin, no
                # credentials, one GET per challenge, no application endpoints.
                if release.wait(12) and not cancelled.is_set():
                    status,body="200 OK",phrase.encode()
        start(status,[("Content-Type",kind),("Content-Length",str(len(body))),("Cache-Control","no-store"),
                      ("Content-Security-Policy","default-src 'none'; connect-src 'self'; script-src 'nonce-qa66'")])
        return [body]
    class Quiet(WSGIRequestHandler):
        timeout=3  # A speculative browser connection cannot stall cleanup indefinitely.
        def log_message(self,*args): pass
    with make_server("127.0.0.1",0,serve,handler_class=Quiet) as httpd:
        thread=Thread(target=httpd.serve_forever,kwargs={"poll_interval":.1},daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}/{tag}/",armed,release
        finally:
            cancelled.set();release.set();httpd.shutdown();thread.join(2)


def readiness_challenges(attempt):
    for tag,focus,phrase in CHALLENGES:
        try:
            attempt(tag,focus,phrase)
            return
        except PoliteCalibrationMiss:
            if tag!="a":
                raise


def contains_phrase(utterances, phrase):
    return (" "+words(phrase)+" ") in (" "+utterances+" ")


class SpeechTrace:
    """One private file identity, append-only evidence, from arming through drain."""
    def __init__(self,path,stream):
        self.path,self.stream=path,stream
        st=os.fstat(stream.fileno())
        self.identity=(st.st_dev,st.st_ino)
        self.start=self.high=st.st_size
        self.count=0
        self.digest=hashlib.sha256(b"").digest()
        self.boundary=True
        if self.start:
            stream.seek(self.start-1)
            self.boundary=stream.read(1)==b"\n"

    def checked_end(self):
        try:
            st=self.path.stat()
        except FileNotFoundError:
            raise RuntimeError("Uncovered Orca trace window: missing") from None
        if (st.st_dev,st.st_ino)!=self.identity:
            raise RuntimeError("Uncovered Orca trace window: replaced")
        if st.st_size<self.high:
            raise RuntimeError("Uncovered Orca trace window: truncated")
        if st.st_size-self.start>2_000_000:
            raise RuntimeError("Uncovered Orca trace window: overflow")
        self.high=st.st_size
        return self.high

    def read(self):
        n=self.checked_end()-self.start
        self.stream.seek(self.start)
        data=self.stream.read(n)
        self.checked_end()  # Recheck identity and high-water after the bounded read.
        if len(data)!=n or hashlib.sha256(memoryview(data)[:self.count]).digest()!=self.digest:
            raise RuntimeError("Uncovered Orca trace window: rewritten")
        self.count,self.digest=n,hashlib.sha256(data).digest()
        clean=data if self.boundary else data.partition(b"\n")[2]
        whole,_,partial=clean.rpartition(b"\n")
        return whole.decode(errors="replace"),n,len(partial)


# Window-wide markers do not attribute an event to a particular AX node.
# Only same physical trace records receive a target-specific marker. Neither
# category counts as Orca speech, even if a debug record contains the full text.
def app_event_markers(new_lines, label, flags, elapsed_ms):
    events={"child_add":"object:children-changed:add","text_insert":"object:text-changed:insert"}
    markers=(*events.items(),
             ("live_handled","WEB: Event to be handled as live region"),
             ("live_ignored","WEB: Ignoring because live region event not to be handled"),
             ("chromium_redundant","CHROMIUM: Event is believed to be redundant live region notification"),
             ("web_duplicate","WEB: Event is believed to be duplicate message"),
             ("inactive_tab","WEB: Live region source is not in active tab"),
             ("queue_pumped","LIVE REGIONS: messages in queue:"),
             ("queue_flushed","WEB: Flushing live region messages"))
    targets=({"key-removal-live":(("terminal","Gemini key removed"),),
              "library-unavailable-reason":(("reason","original Gemini credential for this run is unavailable"),
                                             ("next_step","restore that saved key version"))}.get(label,()))
    def mark(name):flags.setdefault(name+"_first_observed_ms",elapsed_ms)
    for line in new_lines.splitlines():
        if "SPEECH OUTPUT:" in line:continue
        for key,needle in markers:
            if needle in line:
                mark("window_"+key)
                if key in ("queue_flushed","queue_pumped"):
                    flags["window_"+key+"_last_observed_ms"]=elapsed_ms
                    for target,_ in targets:
                        if target+"_in_non_speech_trace_first_observed_ms" in flags:
                            mark("window_"+key+"_after_"+target+"_record")
        lower=line.lower()
        for key,phrase in targets:
            if phrase.lower().split()[0] not in lower or not contains_phrase(words(line),phrase):continue
            mark(key+"_in_non_speech_trace")
            for event,needle in events.items():
                if needle in line:mark(key+"_on_"+event+"_record")


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(3)
        except sp.TimeoutExpired:
            p.kill()
            p.wait(2)


def fresh_quiet_end(stream, fence):
    """Return aligned cursor only for 1.25 s of quiet PCM received after arming."""
    end = stream.seek(0, 2)
    if end % 2 or end-fence < 40000:  # mono signed 16-bit, 16 kHz
        return None
    stream.seek(end-40000)
    tail = stream.read(40000)
    if len(tail) == 40000 and max(map(abs, array("h", tail))) < 80:
        return end


def complete_tail(pcm, matched_samples, elapsed):
    """Wall time alone cannot turn a stopped recorder into a finished capture."""
    return (elapsed >= 1.25 and len(pcm)-matched_samples >= 16000 and len(pcm)>32000
            and max(map(abs,pcm[-16000:]))<80 and sum(abs(v)>100 for v in pcm[:-16000])>=1600)


def settings_windows(tmp, out, prepare, confirm, prepared, removed, env, sink):
    # Navigation is setup, not an accessibility assertion about a button name.
    capture(tmp, "settings-confirm-focus", [], prepare, env, sink, gui=prepared, control=True)
    # Independent recorder/log fence and one actual confirmation. Never retry a write.
    return capture(out, "key-removal-live", ["Gemini key removed"], confirm, env, sink, gui=removed)


def capture(out, label, required, trigger, env, sink, *, gui=None, control=False):
    """Collect one disjoint observation. Health clips never leave the session."""
    trace = Path(env["QA66_ORCA_LOG"])
    raw = out / (label + ".raw")
    flags = dict(orca_line_seen=False,orca_expected=False,pulse_input_seen=False,active_pulse_input=False,routed_speech_stream=False,
                 pcm_has_speech_energy=False,finished_quiet=False)
    setup = label == "settings-confirm-focus"
    if setup and (not control or required or gui is None):
        raise ValueError("Setup cannot produce a speech verdict or a clip")
    polite = next(((tag,focus,phrase) for tag,focus,phrase in CHALLENGES if label=="orca-polite-control-"+tag),None)
    if polite and (not control or required!=[polite[2]] or gui is None):
        raise ValueError("Invalid synthetic polite challenge")
    app = label in ("key-removal-live","library-unavailable-reason","review-cancelled-live")
    require_preroll = polite or app
    def inspect_inputs():
        inputs = json.loads(sp.check_output(["pactl","--format=json","list","sink-inputs"],env=env,timeout=3))
        flags["pulse_input_seen"] |= bool(inputs)
        if any(row.get("corked") not in (True,False,"yes","no") for row in inputs):
            raise RuntimeError("Unclassifiable speech stream: "+label)
        active = [row for row in inputs if row["corked"] in (False,"no")]
        flags["max_concurrent_inputs"] = max(flags["max_concurrent_inputs"],len(active))
        flags["active_pulse_input"] |= bool(active)
        if len(active) > 1:
            # Only whitelisted, bounded structural metadata. Never print arbitrary names/paths, text, or sound.
            def number(value):
                return value if type(value) is int and 0 <= value < 2**32 else None
            def category(value):
                return value if value in ("sd_espeak-ng","speech-dispatcher","Speech Dispatcher","speech dispatcher") else "other"
            flags["conflicting_inputs"] = [
                {**{k:number(row.get(k)) for k in ("index","sink","client","owner_module")},
                 "muted":row.get("mute") if type(row.get("mute")) is bool else None,
                 "corked":False,
                 "binary":category(row.get("properties",{}).get("application.process.binary")),
                 "name":category(row.get("properties",{}).get("application.name"))}
                for row in active[:4]]
            raise RuntimeError("Multiple concurrent audio producers: "+label)
        for row in active:
            flags["active_pulse_input"] = True
            if str(row.get("sink")) != str(sink):
                raise RuntimeError("Unrelated sink: "+label)
            props = row.get("properties", {})
            identity = " ".join(str(props.get(k,"")) for k in
                                ("application.process.binary","application.name")).lower()
            if not any(x in identity for x in ("speech-dispatcher","sd_espeak","speech dispatcher")):
                raise RuntimeError("Unattributed active audio producer: "+label)
        return bool(active)
    flags.update(max_concurrent_inputs=0,pretrigger_quiet_ms=0,trigger_called=False)
    def diagnostic():
        # These two predicates are hardcoded checks against synthetic UI only.
        print("QA66 "+json.dumps({"window":label,"purpose":"setup" if setup else ("control" if control else "application"),
              **flags,**(gui() if gui else {})},sort_keys=True),flush=True)
    try:
        with raw.open("xb") as dest, ExitStack() as observed:
            rec = sp.Popen(["parec", "--raw", "--rate=16000", "--channels=1", "--format=s16le",
                            "--device=qa66.monitor"], stdout=dest, env=env)
            try:
                until(lambda: raw.stat().st_size >= 3200, 3)
                def wait_quiet(prefix, budget, trace_sample=None):
                    # Never credit PCM already queued before the caller's fence.
                    fence = raw.stat().st_size
                    armed_at = time.monotonic()
                    def fresh_quiet():
                        if rec.poll() is not None:
                            raise RuntimeError("Recorder ended in quiet gate: "+label)
                        if trace_sample is not None: trace_sample()
                        inspect_inputs()  # Not post-trigger attribution.
                        with raw.open("rb") as before:
                            return fresh_quiet_end(before, fence)
                    try:
                        offset = until(fresh_quiet, budget)
                    finally:
                        flags[prefix+"_wait_ms"] = round(1000*(time.monotonic()-armed_at))
                        flags[prefix+"_new_pcm_bytes"] = min(2_000_000,max(0,raw.stat().st_size-fence))
                    flags[prefix+"_quiet_ms"] = 1250
                    return offset
                if setup:
                    # Previously allowed 18 s before navigation + 16 s after it.
                    # Use one bounded 30 s budget for the real navigation AND its
                    # natural audio drain. Orca may speak different text or none.
                    deadline = time.monotonic()+30
                    inspect_inputs()
                    flags["trigger_called"] = True
                    trigger()
                    if not all(gui().values()):
                        raise RuntimeError("Confirmation navigation did not prepare the real dialog")
                    flags["setup_navigation_ready"] = True
                    wait_quiet("post_navigation", deadline-time.monotonic())
                    if not all(gui().values()):
                        raise RuntimeError("Confirmation focus changed while setup speech settled")
                    return None  # Never mix these samples or Orca lines into an app capture.
                if require_preroll:
                    t0 = wait_quiet("pretrigger",18 if label == "library-unavailable-reason" else 6)
                else:
                    t0 = raw.stat().st_size
                start = trace.stat().st_size if required and not require_preroll else 0
                lines_cursor=0
                if require_preroll:
                    window=SpeechTrace(trace,observed.enter_context(trace.open("rb",buffering=0)))
                event_start = time.monotonic()
                flags["trigger_called"] = True
                trigger()
                first_match = None
                # Navigation may announce the page and controls before the full denial and next step.
                limit = time.monotonic() + {"library-unavailable-reason":32,"key-removal-live":28}.get(label,16)
                while time.monotonic() < limit:
                    if rec.poll() is not None:
                        raise RuntimeError("Recorder ended early: "+label)
                    flags["routed_speech_stream"] |= inspect_inputs()
                    if required:
                        if require_preroll:
                            lines,n,partial=window.read()
                            flags.update(posttrigger_trace_bytes=n,partial_trace_bytes=partial,
                                         speech_line_count=min(9999,lines.count("SPEECH OUTPUT:")))
                            if app:
                                app_event_markers(lines[lines_cursor:],label,flags,round(1000*(time.monotonic()-event_start)))
                                lines_cursor=len(lines)
                            else:
                                for name,needle in (("live_event_handled","WEB: Event to be handled as live region"),
                                                    ("live_event_ignored","WEB: Ignoring because live region event not to be handled"),
                                                    ("live_queue_pumped","LIVE REGIONS: messages in queue:")):
                                    if needle in lines: flags[name]=True
                            utterances=spoken(lines)
                        else:
                            with trace.open("rb") as f:
                                f.seek(start)
                                utterances=spoken(f.read(2_000_000).decode(errors="replace"))
                        # Only fixed, public labels; no free-form content retained.
                        labels = {
                            "key-removal-live":(("settings_progress","Updating Gemini key"),
                                                ("settings_field","New Gemini API key"),
                                                ("settings_terminal","Gemini key removed")),
                        }
                        for name,token in ((("control_focus_echo",polite[1]),("control_polite",polite[2])) if polite else labels.get(label,())):
                            if contains_phrase(utterances,token):
                                flags.setdefault(name+"_first_observed_ms",round(1000*(time.monotonic()-event_start)))
                        flags["orca_line_seen"] |= bool(utterances)
                        flags["orca_expected"] |= (all(contains_phrase(utterances,p) for p in required)
                                                   if require_preroll else all(words(p) in utterances for p in required))
                    data = raw.read_bytes()[t0:]
                    pcm=array("h",data[:len(data)//2*2])
                    flags["pcm_has_speech_energy"] |= sum(abs(v)>100 for v in pcm[-24000:])>=1600
                    if first_match is None and flags["routed_speech_stream"] and (not required or flags["orca_expected"]):
                        first_match = time.monotonic(), len(pcm)
                    if first_match is not None and complete_tail(pcm,first_match[1],time.monotonic()-first_match[0]):
                        flags["finished_quiet"]=True
                        break
                    time.sleep(.1)
                else:
                    if (polite and not flags["orca_expected"] and flags["orca_line_seen"]
                            and flags["routed_speech_stream"] and flags["pcm_has_speech_energy"]
                            and all(gui().values())):
                        # Check a separate advancing quiet tail and complete trace,
                        # not finished_quiet (which is only set on positive speech).
                        wait_quiet("miss_drain",6,window.read)
                        final,n,partial=window.read()
                        flags.update(posttrigger_trace_bytes=n,partial_trace_bytes=partial,
                                     speech_line_count=min(9999,final.count("SPEECH OUTPUT:")))
                        final_words=spoken(final)
                        if partial==0 and final_words and not contains_phrase(final_words,polite[2]) and all(gui().values()):
                            flags["qualified_calibration_miss"]=True
                            raise PoliteCalibrationMiss("Exact synthetic polite utterance absent: "+label)
                    raise RuntimeError("Incomplete isolated speech window: "+label)
            finally:
                stop(rec)
        if gui and not all(gui().values()):
            raise RuntimeError("Unexpected focus or displayed state: "+label)
        if control:
            return None
        data = raw.read_bytes()[t0:]
        if len(data) > {"library-unavailable-reason":1_412_000,"key-removal-live":1_284_000}.get(label,900_000):
            raise RuntimeError("Oversized recording: "+label)
        wav = out/(label+".wav")
        with wave.open(str(wav),"wb") as f:
            f.setparams((1,2,16000,0,"NONE","not compressed"))
            f.writeframes(data)
        return {"scenario":label,"matched_speech_phrases":required,"clip":wav.name,
                "sha256":hashlib.sha256(wav.read_bytes()).hexdigest(),
                "assessment":"CAPTURED_REQUIRES_INDEPENDENT_LISTENING"}
    finally:
        raw.unlink(missing_ok=True)
        diagnostic()


def webdriver_command(opener, port, path, data=None, method=None, *, timeout=10):
    """Established commands retain their 10s bound; never replay a WebDriver command."""
    req = Request("http://127.0.0.1:"+str(port)+path,
                  None if data is None else json.dumps(data).encode(), method=method,
                  headers={"Content-Type":"application/json"})
    with opener.open(req, timeout=timeout) as response:
        return json.load(response)["value"]


def start_chrome_session(wd, driver, capabilities, *, ready_seconds=5, launch_seconds=30):
    """Poll only GET /status. Send a single POST /session, even on an ambiguous timeout."""
    started = time.monotonic()
    ready_until = started + ready_seconds
    while True:
        remaining = ready_until - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("ChromeDriver readiness timed out before session creation")
        if driver.poll() is not None:
            raise RuntimeError("ChromeDriver exited before session creation")
        try:
            status = wd("/status", timeout=min(.5, remaining))
        except HTTPError:
            raise RuntimeError("Unexpected ChromeDriver readiness response") from None
        except (ConnectionError, URLError):
            # A not-yet-listening driver is normal. Do not swallow the outer
            # collector's signal-raised TimeoutError (a subclass of OSError).
            status = None
        if isinstance(status, dict) and status.get("ready") is True and time.monotonic() < ready_until:
            break
        time.sleep(min(.1, max(0, ready_until-time.monotonic())))

    # ChromeDriver may already have created Chrome when the HTTP client times out.
    # Bound the whole (possibly streaming) request as well as the socket and NEVER
    # resend or continue from a late reply. On failure the outer ExitStack stops
    # the driver and the private desktop/namespace is torn down.
    finished, attempted = Event(), Event()
    outcome = {}
    launched = time.monotonic()
    def create_once():
        try:
            if time.monotonic()-launched >= launch_seconds:
                return
            attempted.set()
            outcome["session"] = wd("/session", capabilities, timeout=launch_seconds)
        except Exception:
            outcome["transport_error"] = True   # Never display raw driver/session/profile data.
        finally:
            finished.set()
    if driver.poll() is not None:
        raise RuntimeError("ChromeDriver exited before session creation")
    Thread(target=create_once, name="single-local-chrome-start", daemon=True).start()
    while not finished.is_set() and driver.poll() is None:
        remaining = launch_seconds-(time.monotonic()-launched)
        if remaining <= 0:
            break
        finished.wait(min(remaining,.1))
    duration = time.monotonic()-launched
    session = outcome.get("session")
    capabilities = session.get("capabilities") if isinstance(session,dict) else None
    accepted = (isinstance(session,dict) and isinstance(session.get("sessionId"),str) and bool(session["sessionId"].strip())
                and isinstance(capabilities,dict) and isinstance(capabilities.get("browserVersion"),str)
                and bool(capabilities["browserVersion"].strip()))
    result = ("driver_exited" if driver.poll() is not None else
              "deadline" if duration > launch_seconds or not finished.is_set() else
              "transport_error" if outcome.get("transport_error") else
              "ready" if accepted else "invalid_session")
    print("QA66_BROWSER_START", json.dumps({"ready_ms":round((launched-started)*1000),
        "launch_ms":round(duration*1000),"result":result,"session_attempts":int(attempted.is_set())}), flush=True)
    if result!="ready":
        raise RuntimeError("Chrome startup unconfirmed; stopping before controls without retry")
    return session


def run(out, env, sink):
    if os.geteuid()==0 or {n for _,n in socket.if_nameindex()}!={"lo"}:
        raise RuntimeError("Use a non-root, loopback-only throwaway runner session")
    out.mkdir(mode=0o700,exist_ok=False)
    with ExitStack() as stack:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        f = stack.enter_context(running_fixture())
        original_studio=f.studio
        posts=[]
        class AuditedFixture:
            def __getattr__(self,name):
                return getattr(original_studio,name)
            def __call__(self,environ,start):
                if environ["REQUEST_METHOD"] not in {"GET","HEAD"}:
                    posts.append((environ["REQUEST_METHOD"],environ["PATH_INFO"]))
                    if posts!=[("POST","/api/providers/key")]:
                        start("405 Method Not Allowed",[("Content-Length","0")])
                        return [b""]
                return original_studio(environ,start)
        f.studio=AuditedFixture()
        before = f.snapshot("accepted")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0)); port=sock.getsockname()[1]
        driver = sp.Popen(["chromedriver","--port="+str(port)],env=env,stdout=sp.DEVNULL)
        stack.callback(stop,driver)
        http=build_opener(ProxyHandler({}))
        def wd(path, data=None, method=None, *, timeout=10):
            return webdriver_command(http,port,path,data,method,timeout=timeout)
        session=start_chrome_session(wd,driver,{"capabilities":{"alwaysMatch":{"browserName":"chrome",
            "goog:chromeOptions":{"args":["--force-renderer-accessibility","--disable-background-networking",
            "--no-first-run","--disable-sync","--user-data-dir="+str(tmp/"chrome")]}}}})
        api="/session/"+session["sessionId"]
        stack.callback(lambda: wd(api,method="DELETE"))
        def js(code):
            return wd(api+"/execute/sync",{"script":"return "+code,"args":[]})
        def key(k):
            active = sp.check_output(["xdotool","getactivewindow","getwindowpid"],env=env,text=True,timeout=2).strip()
            # Check ancestry, not a window title which any program could advertise.
            pid = int(active)
            for _ in range(30):
                if pid == driver.pid:
                    break
                if pid <= 1:
                    raise RuntimeError("Refusing key: active window is not this ChromeDriver browser")
                pid = int(Path("/proc",str(pid),"status").read_text().split("PPid:",1)[1].split()[0])
            else:
                raise RuntimeError("Cannot attribute active window to this specific browser")
            sp.run(["xdotool","key","--clearmodifiers",k],env=env,check=True,timeout=3)
        def tab_to(selector):
            for _ in range(80):
                if js("document.activeElement?.matches("+json.dumps(selector)+")"):
                    return
                key("Tab")
            raise RuntimeError("Keyboard cannot reach required control: "+selector)
        wd(api+"/goog/cdp/execute",{"cmd":"Network.enable","params":{}})
        def calibrate(tag,focus,phrase):
            with sterile_control(tag,focus,phrase) as (url,armed,release):
                wd(api+"/url",{"url":url})
                until(lambda: js("!!document.getElementById('sample')"))
                def focused():
                    return js("location.href==="+json.dumps(url)+" && document.hasFocus() && document.activeElement.id==='sample'")
                def empty():
                    return js("document.getElementById('heard').textContent===''")
                capture(tmp,"orca-focus-control-"+tag,[focus],lambda:tab_to("#sample"),env,sink,
                        gui=lambda:{"focus_expected":focused()},control=True)
                if not focused() or not empty() or armed.is_set() or posts:
                    raise RuntimeError("Synthetic fixture not pristine before activation")
                key("Return")  # Actual keyboard click arms one pending, sterile GET.
                until(armed.is_set,3)
                def deliver():
                    if not focused() or not empty() or not armed.is_set() or release.is_set() or posts:
                        raise RuntimeError("Synthetic polite control was not safely armed")
                    release.set()  # Only the fixture HTTP response, after the fresh PCM/trace fences.
                capture(tmp,"orca-polite-control-"+tag,[phrase],deliver,env,sink,control=True,
                        gui=lambda:{"focus_expected":focused(),"dom_expected":js("document.getElementById('heard').textContent==="+json.dumps(phrase))})
        readiness_challenges(calibrate)
        # No app navigation or credential/header before successful readiness.
        wd(api+"/goog/cdp/execute",{"cmd":"Network.setExtraHTTPHeaders","params":{"headers":{"Authorization":f.studio.credential}}})
        wd(api+"/url",{"url":f.url+"/settings"})
        until(lambda: js("document.querySelector('#provider-key-remove')?.hidden===false"))
        for close_key in ("Return","Escape"):
            tab_to("#provider-key-remove");key("Return")
            until(lambda: js("document.querySelector('#provider-key-dialog').open"))
            if close_key == "Return":
                tab_to("#provider-key-cancel")
            key(close_key)
            until(lambda: js("!document.querySelector('#provider-key-dialog').open"))
            assert js("document.activeElement===document.getElementById('provider-key-remove')"
                      " && !document.activeElement.matches(':disabled,[hidden]') && document.activeElement.getClientRects().length>0")
            assert f.snapshot("accepted")==before and not posts, "Dismissal must not POST or change the synthetic run"
        def prepare_confirmation():
            # Both deliberate dismissals already restored focus. Do not silently
            # traverse unrelated controls or press Return if the fixture drifted.
            if posts or f.snapshot("accepted")!=before or not js("document.hasFocus() && !document.getElementById('provider-key-dialog').open && document.activeElement.id==='provider-key-remove'"):
                raise RuntimeError("Settings not pristine before arming")
            key("Return")
            until(lambda: js("document.getElementById('provider-key-dialog').open"))
            tab_to("#provider-key-confirm")
        def prepared():
            return {"focus_expected":js("document.hasFocus() && document.getElementById('provider-key-dialog').open && document.activeElement.id==='provider-key-confirm'"),
                    "status_empty":js("document.getElementById('provider-key-status').textContent.trim()===''")}
        def confirm_key_removal():
            if posts or f.snapshot("accepted")!=before or not all(prepared().values()):
                raise RuntimeError("Settings confirmation or terminal state changed before keyboard activation")
            key("Return")
        records=[settings_windows(tmp,out,prepare_confirmation,confirm_key_removal,prepared,lambda:{
                "focus_expected":js("document.activeElement.id==='provider-key'"),
                "dom_expected":js("document.getElementById('provider-key-status').textContent.trim()==='Gemini key removed.'")},
                env,sink)]
        assert js("document.getElementById('key-status').textContent.trim()")== "Not configured"
        assert js("document.activeElement?.id==='provider-key'"), "Focus must reach surviving key input after removal"
        after=f.snapshot("accepted")
        assert not after["current_key_configured"] and before["current_key_configured"]
        assert all(before[k]==after[k] for k in ("pin_identity_sha256","receipt_identity_sha256","exposure_cents"))
        wd(api+"/url",{"url":f.url+"/library"})
        selector='a[href="/runs/'+f.runs["missing_pin"]+'#saved-run-recovery"]'
        until(lambda: js("!!document.querySelector("+json.dumps(selector)+")"))
        tab_to(selector)
        def open_saved_run():
            if not js("document.hasFocus() && location.pathname==='/library' && document.activeElement.matches("+json.dumps(selector)+")"):
                raise RuntimeError("Library focus changed before keyboard activation")
            key("Return")
        records.append(capture(out,"library-unavailable-reason",
             ["original Gemini credential for this run is unavailable","restore that saved key version"],
             open_saved_run,env,sink,gui=lambda:{
                 "focus_expected":js("document.activeElement.id==='saved-run-recovery'"),
                 "navigation_expected":js("location.pathname+location.hash")=="/runs/"+f.runs["missing_pin"]+"#saved-run-recovery",
                 "dom_expected":"restore that saved key version" in words(js("document.getElementById('run-recovery-status')?.textContent||''"))}))
        assert js("location.pathname+location.hash") == "/runs/"+f.runs["missing_pin"]+"#saved-run-recovery"
        assert not js("document.querySelector('[data-recovery-action]')")
        assert "restore that saved key version" in words(js("document.getElementById('run-recovery-status').textContent"))
        assert posts==[("POST","/api/providers/key")] and f.studio.worker is None and not f.blocked
        report={"head":sp.check_output(["git","rev-parse","HEAD"],text=True).strip(),
                "browser":session["capabilities"]["browserVersion"], "samples":records,
                "current_key":[True,False],"exposure_cents":[before["exposure_cents"],after["exposure_cents"]],
                "pin_and_original_receipt_unchanged":True,"provider_attempts":0,
                "dismissals":{"cancel":{"focus":"provider-key-remove","posts":0},
                              "escape":{"focus":"provider-key-remove","posts":0}},"total_mutating_requests":1}
        (out/"report.json").write_text(json.dumps(report,indent=2)+"\n")
        print("Captured two synthetic speech scenarios. Reviewer must listen; not a speech acceptance verdict.")



def launch(out, *, app_probe=run):
    """Own every session service. No inherited display, accessibility bus, audio or desktop state."""
    if os.getuid()==0 or {name for _,name in socket.if_nameindex()}!={"lo"}:
        raise RuntimeError("Requires dedicated unprivileged, loopback-only disposable namespace")
    # Trusted runner scaffolding mounts a new /tmp tmpfs and starts this launcher as PID 1.
    # Refuse a personal/shared host, including one which simply disabled networking.
    if os.getpid()!=1 or sp.check_output(["/usr/bin/findmnt","-n","-T","/tmp","-o","TARGET,FSTYPE"],text=True).split()!=["/tmp","tmpfs"]:
        raise RuntimeError("Requires private PID namespace (launcher PID 1) and fresh /tmp tmpfs")
    os.umask(0o077)
    def deadline(_sig,_frame):
        raise TimeoutError("Speech collector exceeded 170s; aborting without approval")
    signal.signal(signal.SIGALRM,deadline)
    signal.alarm(170)
    with ExitStack() as stack:
        stack.callback(signal.alarm,0)
        root=Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp",prefix="qa66-private-")))
        if any(Path("/tmp/.X11-unix").glob("X*")):
            raise RuntimeError("Refusing pre-existing X11 server")
        runtime=root/"run";runtime.mkdir(mode=0o700)
        env={"PATH":"/usr/local/bin:/usr/bin:/bin","LANG":"C.UTF-8","HOME":str(root),
             "XDG_RUNTIME_DIR":str(runtime),"XDG_CONFIG_HOME":str(root/"config"),
             "XAUTHORITY":str(root/"xauth"),"DISPLAY":":77",
             "DBUS_SESSION_BUS_ADDRESS":"unix:path="+str(runtime/"bus"),
             "PULSE_SERVER":"unix:"+str(runtime/"pulse.sock"),"PULSE_SINK":"qa66",
             "NO_AT_BRIDGE":"0","QA66_ORCA_LOG":str(root/"orca.log")}
        def child(args):
            proc=sp.Popen(args,env=env,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
            stack.callback(stop,proc)
            return proc
        def cmd(*args):
            return sp.check_output(args,env=env,timeout=7,text=True)
        def probe(*args):
            def ready():
                try:
                    return bool(cmd(*args))
                except (sp.CalledProcessError,sp.TimeoutExpired):
                    return False
            return ready
        cmd("xauth","-f",env["XAUTHORITY"],"add",":77",".",secrets.token_hex(16))
        child(["Xvfb",":77","-screen","0","1280x900x24","-auth",env["XAUTHORITY"],"-nolisten","tcp"])
        until(probe("xdpyinfo"),6)
        child(["dbus-daemon","--session","--nofork","--nopidfile","--address="+env["DBUS_SESSION_BUS_ADDRESS"]])
        until(lambda:(runtime/"bus").is_socket(),5)
        child(["openbox"])
        child(["pulseaudio","-n","--daemonize=no","--exit-idle-time=-1",
               "-L","module-native-protocol-unix socket="+str(runtime/"pulse.sock"),"-L","module-null-sink sink_name=qa66"])
        until(probe("pactl","info"),5)
        sinks=json.loads(cmd("pactl","--format=json","list","sinks"))
        if len(sinks)!=1 or sinks[0]["name"]!="qa66":
            raise RuntimeError("Sound session must contain only the dedicated qa66 sink")
        cmd("gsettings","set","org.gnome.desktop.interface","toolkit-accessibility","true")
        # Desktop bus activation is confined to this freshly launched bus, display, home and isolated namespace.
        cmd("gdbus","call","--session","--dest","org.a11y.Bus","--object-path","/org/a11y/bus",
            "--method","org.a11y.Bus.GetAddress")
        # Own a foreground dispatcher; never auto-discover additional installed synthesis engines.
        conf=Path(env["XDG_CONFIG_HOME"])/"speech-dispatcher";conf.mkdir(parents=True)
        mods=root/"speech-modules";mods.mkdir()
        paths=[Path(x) for x in cmd("dpkg-query","-L","speech-dispatcher-espeak-ng").splitlines()]
        engine,=[p for p in paths if p.name=="sd_espeak-ng" and p.is_file() and os.access(p,os.X_OK)]
        (mods/"sd_espeak-ng").symlink_to(engine)
        engine_conf=Path("/etc/speech-dispatcher/modules/espeak-ng.conf")
        if not engine_conf.is_file():
            raise RuntimeError("Missing distro eSpeak NG configuration")
        (conf/"speechd.conf").write_text('DisableAutoSpawn\nAudioOutputMethod "pulse"\n'
                f'AddModule "espeak-ng" "sd_espeak-ng" "{engine_conf}"\nDefaultModule espeak-ng\n')
        ssdir=runtime/"speech-dispatcher";ssdir.mkdir(mode=0o700)
        ss=ssdir/"speechd.sock";env["SPEECHD_ADDRESS"]="unix_socket:"+str(ss)
        dispatcher=child(["speech-dispatcher","--run-single","--config-dir",str(conf),"--module-dir",str(mods),
                          "--communication-method","unix_socket","--socket-path",str(ss),"--timeout","0"])
        until(ss.is_socket,6)
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as peer:
            peer.settimeout(2);peer.connect(str(ss))
            pid,uid,_=struct.unpack("3i",peer.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
            if dispatcher.poll() is not None or pid!=dispatcher.pid or uid!=os.getuid():
                raise RuntimeError("Speech service socket is not owned by the private dispatcher")
        print("QA66 owned_speech_dispatcher=true configured_engine=espeak-ng configured_output=pulse",flush=True)
        # Keep the recorder sampling *while* the speech client speaks. Its exit status alone isn't audio.
        control_processes=[]
        def say_control():
            control_processes.append(child(["spd-say","-w","Isolated audio rendering calibration for this disposable session"]))
        capture(root,"renderer-control",[],say_control,env,sinks[0]["index"],control=True)
        if not control_processes or control_processes[0].wait(timeout=4)!=0:
            raise RuntimeError("Speech Dispatcher calibration command did not finish")
        orca=child(["orca","--replace","--debug-file="+env["QA66_ORCA_LOG"]])
        trace=Path(env["QA66_ORCA_LOG"])
        def orca_ready():
            if orca.poll() is not None:
                raise RuntimeError("Private Orca process stopped before UI verification")
            if not trace.is_file():
                return False
            with trace.open("rb") as f:
                log=f.read(2_000_000).decode(errors="replace")
            if "SPEECH: Not available" in log:
                raise RuntimeError("Private Orca reported no speech backend")
            return bool(re.search(r"SPEECH: Using speech server factory:[^\n]*speechdispatcherfactory",log))
        until(orca_ready,12)
        print('QA66 private_orca_speech_dispatcher_selected=true',flush=True)
        app_probe(out.resolve(),env,sinks[0]["index"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("output",type=Path)
    launch(p.parse_args().output)

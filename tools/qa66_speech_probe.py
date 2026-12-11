"""Opt-in #66 Orca evidence collector. Exit 0 = capture available, not listening acceptance."""
import argparse
from array import array
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess as sp
import sys
import tempfile
import secrets
import signal
import time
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


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(3)
        except sp.TimeoutExpired:
            p.kill()
            p.wait(2)


def capture(out, label, required, trigger, env, sink):
    trace = Path(env["QA66_ORCA_LOG"])
    raw = out / (label + ".raw")
    try:
        with raw.open("xb") as dest:
            rec = sp.Popen(["parec", "--raw", "--rate=16000", "--channels=1", "--format=s16le",
                            "--device=qa66.monitor"], stdout=dest, env=env)
            try:
                until(lambda: raw.stat().st_size >= 3200, 3)
                t0 = raw.stat().st_size
                start = trace.stat().st_size
                trigger()
                source_seen = False
                last = ""
                first_matching_at = None
                limit = time.monotonic() + 16
                while time.monotonic() < limit:
                    if rec.poll() is not None:
                        raise RuntimeError("Recorder ended early")
                    # Dedicated PulseAudio session + sink. Reject *any* other active producer.
                    inputs = json.loads(sp.check_output(["pactl","--format=json","list","sink-inputs"],env=env,timeout=3))
                    for row in inputs:
                        if row.get("corked") not in (False, "no"):
                            continue
                        props = row.get("properties", {})
                        if str(row.get("sink")) != str(sink):
                            raise RuntimeError("Speech stream did not belong to dedicated recorded sink")
                        identity = " ".join(str(props.get(k,"")) for k in
                                    ("application.process.binary","application.name")).lower()
                        if not any(x in identity for x in ("speech-dispatcher","sd_espeak","speech dispatcher")):
                            raise RuntimeError("Non-Orca/speech-service audio; cannot attribute this clip")
                        source_seen = True
                    with trace.open("rb") as f:
                        f.seek(start)
                        last = spoken(f.read(2_000_000).decode(errors="replace"))
                    # Continue recording a bounded tail even after Orca logs the phrase, as logging precedes synthesis.
                    if source_seen and all(words(p) in last for p in required):
                        first_matching_at = first_matching_at or time.monotonic()
                    # Finishing requires active speech already captured and a continuous final second of near silence.
                    if first_matching_at and time.monotonic()-first_matching_at >= 1.25:
                        b = raw.read_bytes()[t0:]
                        if len(b)>64000:
                            pcm=array("h",b[:len(b)//2*2])
                            if max(map(abs,pcm[-16000:]))<80 and sum(abs(v)>100 for v in pcm[:-16000])>=1600:
                                break
                    time.sleep(.1)
                else:
                    raise RuntimeError("Missing attributable speech output and/or actual speech-service stream: "+label)
            finally:
                stop(rec)
        data = raw.read_bytes()[t0:]
        samples = array("h")
        samples.frombytes(data)
        if not samples or sum(abs(v)>100 for v in samples) < 1600 or len(data)>900_000:
            raise RuntimeError("Missing, silent or oversized recording: "+label)
        wav = out/(label+".wav")
        with wave.open(str(wav),"wb") as f:
            f.setparams((1,2,16000,0,"NONE","not compressed"))
            f.writeframes(data)
        return {"scenario":label,"matched_speech_phrases":required,"clip":wav.name,
                "sha256":hashlib.sha256(wav.read_bytes()).hexdigest(),
                "assessment":"CAPTURED_REQUIRES_INDEPENDENT_LISTENING"}
    finally:
        raw.unlink(missing_ok=True)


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
        def wd(path, data=None, method=None):
            req=Request("http://127.0.0.1:"+str(port)+path,
                        None if data is None else json.dumps(data).encode(),method=method,
                        headers={"Content-Type":"application/json"})
            with http.open(req,timeout=10) as result:
                return json.load(result)["value"]
        def ready():
            try:
                return wd("/status")["ready"]
            except OSError:
                return False
        until(ready,5)
        session=wd("/session",{"capabilities":{"alwaysMatch":{"browserName":"chrome",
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
        tab_to("#provider-key-remove"); key("Return"); tab_to("#provider-key-confirm")
        # Stop any audible focus echo before measuring the *automatic* live-region update.
        key("Control_L"); time.sleep(.5)
        records=[capture(out,"key-removal-live",["Gemini key removed"],lambda:key("Return"),env,sink)]
        assert js("document.getElementById('key-status').textContent.trim()")== "Not configured"
        assert js("document.activeElement?.id==='provider-key'"), "Focus must reach surviving key input after removal"
        after=f.snapshot("accepted")
        assert not after["current_key_configured"] and before["current_key_configured"]
        assert all(before[k]==after[k] for k in ("pin_identity_sha256","receipt_identity_sha256","exposure_cents"))
        wd(api+"/url",{"url":f.url+"/library"})
        selector='a[href="/runs/'+f.runs["missing_pin"]+'#run-recovery-status"]'
        until(lambda: js("!!document.querySelector("+json.dumps(selector)+")"))
        tab_to(selector); key("Control_L");time.sleep(.5)
        records.append(capture(out,"library-unavailable-reason",
             ["original Gemini credential for this run is unavailable","restore that saved key version"],
             lambda:key("Return"),env,sink))
        assert js("location.pathname+location.hash") == "/runs/"+f.runs["missing_pin"]+"#run-recovery-status"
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



def launch(out):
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
        cmd("spd-say","-w","Isolated audio calibration")
        orca=child(["orca","--replace","--debug-file="+env["QA66_ORCA_LOG"]])
        until(lambda: orca.poll() is None and Path(env["QA66_ORCA_LOG"]).exists(),6)
        run(out.resolve(),env,sinks[0]["index"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("output",type=Path)
    launch(p.parse_args().output)

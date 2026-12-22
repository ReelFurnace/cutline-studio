"""No-output, headed native 200% local Review recovery (synthetic fixture only)."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess as sp
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
_STAGES = frozenset(["ENTRY","DESKTOP_CONTRACT","X_AUTH","X_DISPLAY","WINDOW_MANAGER","SOURCE_IMPORT","STOCK_STORE","CHROME_DRIVER","PREVIOUS_EXPORT","HELD_WORKER_SETUP","BASELINE_BROWSER_FLOW","ZOOM_CLEAR_METRICS","ZOOM_BASELINE","ZOOM_INCREMENTS","ZOOM_REVIEW_REFLOW","NATIVE_NO_PAY_COPY","NATIVE_CHECK_FOCUS","NATIVE_FORWARD_TAB","NATIVE_REVERSE_TAB","READ_ONLY_COMMAND_CHECK","SEND_ONE_LOCAL_COMMAND","SAME_SCOPED_RECEIPT","LOCAL_WORKER_VERIFY","KEYBOARD_DOWNLOADS","FINAL_INVARIANTS","COMPLETE_TEARDOWN"])
_PHASE = "ENTRY"


def stage(name):
    global _PHASE
    if name not in _STAGES:
        raise ValueError("Unknown evidence phase.")
    _PHASE = name


def require(condition):
    if not condition:
        raise RuntimeError("Native local Review recovery evidence did not qualify.")


def wait(check, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(.1)
    raise RuntimeError("Native observation deadline elapsed.")


class NativeActuator:
    def __init__(self, env):
        self.browser_env = dict(env)
        self.base = None

    stage = staticmethod(stage)

    def bind(self, driver, command, api, cdp, js):
        self.driver, self.cdp, self.js = driver, cdp, js
        command(api + "/window/maximize", {})

    def key(self, name):
        require(name in {"ctrl+0", "ctrl+plus", "Tab", "shift+Tab", "Return"})
        pid = int(sp.check_output(["xdotool", "getactivewindow", "getwindowpid"],
                                  env=self.browser_env, text=True, timeout=2).strip())
        for _ in range(30):
            if pid == self.driver.pid:
                break
            require(pid > 1)
            pid = int(Path("/proc", str(pid), "status").read_text().split("PPid:", 1)[1].split()[0])
        else:
            require(False)
        sp.run(["xdotool", "key", "--clearmodifiers", name],
               env=self.browser_env, check=True, timeout=3)

    def measure(self):
        return self.js("return [innerWidth,outerWidth,devicePixelRatio,visualViewport.scale]")

    def enter_zoom(self):
        previous = _PHASE
        stage("ZOOM_CLEAR_METRICS")
        self.cdp("Emulation.clearDeviceMetricsOverride")
        wait(lambda: self.js("return document.hasFocus()"), 3)
        stage("ZOOM_BASELINE")
        self.key("ctrl+0")
        def at_baseline():
            m = self.measure()
            return m if m[0] >= 900 and m[2] > 0 and abs(m[3]-1) <= .01 else None
        self.base = wait(at_baseline, 3)
        m = self.base
        stage("ZOOM_INCREMENTS")
        for _ in range(6):
            before = m[2]
            self.key("ctrl+plus")
            def advanced():
                now = self.measure()
                return now if now[2] > before else None
            m = wait(advanced, 3)
            if abs(m[2] / self.base[2] - 2) <= .01:
                break
        stage("ZOOM_REVIEW_REFLOW")
        self.verify_zoom()
        stage(previous)

    def verify_zoom(self):
        require(self.base is not None)
        m = self.measure()
        require(abs(m[2]/self.base[2]-2) <= .01 and m[1] == self.base[1]
                and abs(2*m[0]-self.base[0]) <= 4 and abs(m[3]-self.base[3]) <= .01)
        require(self.js("return document.hasFocus() && document.documentElement.scrollWidth <= innerWidth + 1"))

    def focus(self, selector, *, fresh=False):
        self.verify_zoom()
        target = json.dumps(selector)

        def at_target():
            return self.js("return document.hasFocus() && document.activeElement?.matches(" + target + ")")

        def visible_target():
            return self.js("const e=document.activeElement,r=e.getBoundingClientRect();"
                "return document.hasFocus() && e.matches(" + target + ")"
                " && !e.disabled && !e.closest('[hidden]') && e.matches(':focus-visible')"
                " && r.width>0 && r.height>0 && r.left>=0 && r.right<=innerWidth"
                " && r.top>=0 && r.bottom<=innerHeight"
                " && e.contains(document.elementFromPoint((r.left+r.right)/2,(r.top+r.bottom)/2));")

        # Zoom may preserve pre-zoom activeElement. Require actual keyboard
        # reentry for the first native witness without forcing focus or scroll.
        if fresh:
            if at_target():
                self.key("shift+Tab")

                def displaced():
                    return self.js("return document.hasFocus() && !!document.activeElement"
                                   " && !document.activeElement.matches(" + target + ")")

                wait(displaced, 2)
            # Even if the page asynchronously targets Check while the first
            # predicate is running, this branch must send a real Tab.
            self.key("Tab")
        for _ in range(80):
            if at_target():
                wait(visible_target, 2)
                return
            self.key("Tab")
        require(False)

    def press(self, selector):
        self.focus(selector)
        self.key("Return")

    def reset_zoom(self):
        self.key("ctrl+0")
        wait(lambda: abs(self.measure()[2]/self.base[2]-1) <= .01, 3)
        m = self.measure()
        require(m[1] == self.base[1] and abs(m[0]-self.base[0]) <= 2)


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=4)


def main():
    stage("DESKTOP_CONTRACT")
    require(os.geteuid() != 0 and os.getpid() == 1)
    require({name for _, name in socket.if_nameindex()} == {"lo"})
    require(sp.check_output(["/usr/bin/findmnt","-n","-T","/tmp","-o","TARGET,FSTYPE"],
                            text=True,timeout=2).split() == ["/tmp","tmpfs"])
    require(not any(Path("/tmp/.X11-unix").glob("X*")))
    os.umask(0o077)
    def expire(_sig, _frame):
        raise TimeoutError("Isolated native browser deadline elapsed.")
    signal.signal(signal.SIGALRM, expire)
    signal.alarm(150)
    with ExitStack() as stack:
        stack.callback(signal.alarm, 0)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp", prefix="qa97-recovery-")))
        runtime = home / "run"
        runtime.mkdir(mode=0o700)
        env = {"PATH":"/usr/local/bin:/usr/bin:/bin","LANG":"C.UTF-8","HOME":str(home),
               "XDG_RUNTIME_DIR":str(runtime),"XDG_CONFIG_HOME":str(home/"config"),
               "XAUTHORITY":str(home/"xauth"),"DISPLAY":":78"}
        stage("X_AUTH")
        sp.run(["xauth","-f",env["XAUTHORITY"],"add",":78",".",secrets.token_hex(16)],env=env,
               check=True,timeout=5,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
        def child(args):
            proc = sp.Popen(args,env=env,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
            stack.callback(stop,proc)
            return proc
        stage("X_DISPLAY")
        xv = child(["Xvfb",":78","-screen","0","1280x900x24","-auth",env["XAUTHORITY"],"-nolisten","tcp"])
        def ready():
            require(xv.poll() is None)
            return sp.run(["xdpyinfo"],env=env,timeout=2,stdout=sp.DEVNULL,stderr=sp.DEVNULL).returncode == 0
        wait(ready, 6)
        stage("WINDOW_MANAGER")
        wm = child(["openbox"])
        def wm_ready():
            require(wm.poll() is None)
            q = sp.run(["xprop","-root","_NET_SUPPORTING_WM_CHECK"],env=env,timeout=2,
                       stdout=sp.PIPE, stderr=sp.DEVNULL,text=True)
            return q.returncode == 0 and "window id # 0x" in q.stdout
        wait(wm_ready, 6)
        stage("SOURCE_IMPORT")
        from qa97_saved_reader import run
        run(local_recovery_only=True, native_actuator=NativeActuator(env))
        stage("COMPLETE_TEARDOWN")


if __name__ == "__main__":
    print("QA97_RECOVERY_APP_ENTERED", flush=True)
    try:
        main()
    except Exception:
        print("QA97_RECOVERY_HELD_" + _PHASE, file=sys.stderr, flush=True)
        raise SystemExit(1) from None

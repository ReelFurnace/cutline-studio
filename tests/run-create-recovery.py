"""Exercise browser Create code against a private SQLite fixture app, without a worker."""
from contextlib import ExitStack
from multiprocessing import get_context
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from wsgiref.simple_server import make_server

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from cutline.db import Store
from cutline.server import Quiet, Studio

PASSWORD="offline-recovery-harness-only"


def serve_paused(data,ready,writes):
    # A separate process is necessary: Live.deployment_enabled reads env on
    # every request, so do not flip a process-global variable between threads.
    with patch.dict(os.environ,{"CUTLINE_ENABLE_LIVE":"0"}):
        app=Studio(Store(data,require_existing=True),PASSWORD)
        assert not app.live.deployment_enabled and app.worker is None and app.supervisor is None
        def check_only(environ,start):
            if environ["REQUEST_METHOD"] not in ("GET","HEAD"):
                writes.value+=1
                start("405 Method Not Allowed",[("Content-Length","0")])
                return [b""]
            return app(environ,start)
        with make_server("127.0.0.1",0,check_only,handler_class=Quiet) as server:
            ready.send(server.server_port)
            ready.close()
            server.serve_forever()


def stop_paused(process):
    process.terminate()
    process.join(timeout=5)
    if process.is_alive():
        process.kill()
        process.join(timeout=5)
    if process.is_alive():
        raise RuntimeError("The paused Create fixture did not stop.")


def main():
    with TemporaryDirectory() as data, patch.dict(os.environ,{"CUTLINE_ENABLE_LIVE":"1",
            "CUTLINE_GEMINI_KEY":"offline-harness-fake-key","PATH":os.environ.get("PATH",os.defpath)},clear=True), ExitStack() as stack:
        current=Studio(Store(data),PASSWORD)
        assert current.live.deployment_enabled and current.worker is None and current.supervisor is None
        server=stack.enter_context(make_server("127.0.0.1",0,current,handler_class=Quiet))
        worker=Thread(target=server.serve_forever,daemon=True)
        worker.start()
        stack.callback(worker.join)
        stack.callback(server.shutdown)
        ctx=get_context("spawn")
        receive,send=ctx.Pipe(duplex=False)
        stack.callback(receive.close)
        stack.callback(send.close)
        paused_writes=ctx.Value("i",0,lock=False)
        paused=ctx.Process(target=serve_paused,args=(data,send,paused_writes))
        paused.start()
        stack.callback(stop_paused,paused)
        send.close()
        assert receive.poll(8),"the paused Create fixture did not start"
        paused_port=receive.recv()
        assert type(paused_port) is int and 0<paused_port<=65535
        subprocess.run(["node","tests/choice-refresh.cjs"],check=True)
        subprocess.run(["node","tests/library-pagination.cjs"],check=True)
        subprocess.run(["node","tests/run-actions.cjs"],check=True)
        subprocess.run(["node","tests/youtube-consent.cjs"],check=True)
        subprocess.run(["node","tests/create-recovery.cjs",f"http://127.0.0.1:{server.server_port}",
                        f"http://127.0.0.1:{paused_port}"],check=True)
        assert paused_writes.value==0,"the paused predecessor browser attempted a write"


if __name__=="__main__":
    main()

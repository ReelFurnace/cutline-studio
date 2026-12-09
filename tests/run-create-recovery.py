"""Exercise browser Create code against a private SQLite fixture app, without a worker."""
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

with TemporaryDirectory() as data, patch.dict(os.environ,{"CUTLINE_ENABLE_LIVE":"1",
        "CUTLINE_GEMINI_KEY":"offline-harness-fake-key","PATH":os.environ.get("PATH",os.defpath)},clear=True):
    # The live admission path uses a fake key and no worker, so no provider can be called.
    with make_server("127.0.0.1",0,Studio(Store(data),"offline-recovery-harness-only"),handler_class=Quiet) as server:
        worker=Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            subprocess.run(["node","tests/choice-refresh.cjs"],check=True)
            subprocess.run(["node","tests/library-pagination.cjs"],check=True)
            subprocess.run(["node","tests/run-actions.cjs"],check=True)
            subprocess.run(["node","tests/youtube-consent.cjs"],check=True)
            subprocess.run(["node","tests/create-recovery.cjs",f"http://127.0.0.1:{server.server_port}"],check=True)
        finally:
            server.shutdown()
            worker.join()

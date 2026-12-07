"""Exercise browser Create code against a private SQLite fixture app, without a worker."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from wsgiref.simple_server import make_server

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from cutline.db import Store
from cutline.server import Quiet, Studio

with TemporaryDirectory() as data:
    with make_server("127.0.0.1",0,Studio(Store(data),None),handler_class=Quiet) as server:
        worker=Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            subprocess.run(["node","tests/choice-refresh.cjs"],check=True)
            subprocess.run(["node","tests/create-recovery.cjs",f"http://127.0.0.1:{server.server_port}"],check=True)
        finally:
            server.shutdown()
            worker.join()

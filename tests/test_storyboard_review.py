import base64
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from wsgiref.simple_server import make_server

from cutline.db import Store
from cutline.server import Quiet, Studio


class StoryboardReviewTests(unittest.TestCase):
    def test_storyboard_and_player_use_the_same_authorized_completed_run(self):
        # Real WSGI and store; the browser harness substitutes only DOM and
        # video decoding. No provider, worker, or production credentials.
        with TemporaryDirectory() as root, patch.dict("os.environ",{"PATH":os.environ.get("PATH",os.defpath)},clear=True):
            store=Store(root)
            rid=store.create("Four-beat story fixture","Kore","fixture",0)
            beats=[{"beat":i,"frames":60,"text":f"Editorial narration {i}",
                    "prompt":f"Subject: light | Action: scene {i} | End state: done",
                    "reference_digests":["never-public"],"model":"never-public"}
                   for i in range(1,5)]
            artifact=Path(root)/rid/"video.mp4"
            artifact.parent.mkdir()
            artifact.write_bytes(b"offline-video-fixture")
            with store.tx() as cx:
                cx.execute("UPDATE runs SET state='review',manifest=? WHERE id=?",(json.dumps(beats),rid))
            studio=Studio(store,"storyboard-fixture-only")
            # Isolate transcoding only; real authenticated routes validate the
            # action/version and the real store commits the approval.
            with patch("cutline.server.captioned_export") as export, make_server("127.0.0.1",0,studio,handler_class=Quiet) as server:
                worker=Thread(target=server.serve_forever,daemon=True)
                worker.start()
                try:
                    subprocess.run(["node","tests/storyboard-review.cjs",
                                    f"http://127.0.0.1:{server.server_port}",rid,
                                    base64.b64encode(b"owner:storyboard-fixture-only").decode()],
                                   check=True,timeout=15)
                    export.assert_called_once_with(Path(root)/rid)
                finally:
                    server.shutdown()
                    worker.join()

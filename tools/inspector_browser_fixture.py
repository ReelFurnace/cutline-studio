"""Disposable real WSGI inspector for reflow/keyboard acceptance, no worker/providers."""
from contextlib import ExitStack
import copy
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from wsgiref.simple_server import make_server
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from cutline.db import Store
from cutline.server import Studio, Quiet
from cutline import providers
from cutline.v3.director_journal import DirectorJournal
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.store import V3Store
from test_v3_director import CORPUS

EVIDENCE = Path(__file__).resolve().parents[1] / "evidence"
EVIDENCE.mkdir(exist_ok=True)
MODE = EVIDENCE / "browser-mode.json"


def main():
    blocked = []
    def deny(*args, **kwargs):
        blocked.append("provider")
        raise AssertionError("No providers in inspector browser fixture")
    original_connect = socket.socket.connect
    def local_connect(sock, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            blocked.append("external_socket")
            raise AssertionError("No external sockets in inspector browser fixture")
        return original_connect(sock, address)
    with TemporaryDirectory(prefix="cutline-inspector-browser-") as data, ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_DIRECTOR_JOURNAL": "1", "CUTLINE_ENABLE_LIVE": "0"}, clear=True))
        stack.enter_context(patch.object(socket.socket, "connect", local_connect))
        for name in ("gemini", "submit", "poll", "download"):
            stack.enter_context(patch.object(providers.Live, name, deny))
        stack.enter_context(patch.object(providers, "build_opener", deny))
        legacy = Store(data)
        legacy.save_workspace({"name":"Offline browser acceptance","brief":"Saved synthetic story fixture","voice":"Kore","cap":550})
        store = V3Store(legacy, TrustedScope("owner", "default"))
        service = DirectorJournal(store)
        case = copy.deepcopy(next(c for c in CORPUS["cases"] if c["id"] == "science_prism_30"))
        literal_url = "https://example.test/" + "legitimate-path-" * 100
        brief = "Trace this supplied research identifier without changing its text: " + "identifier" * 180
        case["brief"]["brief"] = brief
        case["brief"]["sources"][0]["url"] = literal_url
        context = service.create_context({"request_id":"browser-source","sources":case["brief"]["sources"]})
        result = service.create_job({"request_id":"browser-job","mode":"offline_import",
            "brief":{k:v for k,v in case["brief"].items() if k != "sources"},
            "source_context_revision_id":context["revision_id"],"responses":[canonical(case["candidate"])]})
        job = result["job_id"]
        assert service.execute(job)["state"] == "valid_draft"
        password = "offline-inspector-browser-only"
        studio = Studio(legacy, password)
        assert studio.worker is None and studio.supervisor is None
        def app(environ, start_response):
            if environ["REQUEST_METHOD"] not in ("GET", "HEAD"):
                raw = b"Offline browser fixture forbids writes"
                start_response("405 Method Not Allowed", [("Content-Type","text/plain"),("Content-Length",str(len(raw)))])
                return [raw]
            mode = json.loads(MODE.read_text()) if MODE.exists() else {}
            path = environ["PATH_INFO"]
            if path.startswith("/api/v3/"):
                if mode.get("delay"):
                    time.sleep(0.9)
                if mode.get("scope_changed"):
                    # Exercise the REAL scoped read rejection, not a substituted
                    # JSON response or an actual account/production mutation.
                    environ["HTTP_X_CUTLINE_REVIEW_SCOPE"] = "other/default"
            def capture(status, headers):
                with (EVIDENCE / "requests.jsonl").open("a") as log:
                    log.write(json.dumps({"method":environ["REQUEST_METHOD"],"path":path,"status":status})+"\n")
                start_response(status, headers)
            return studio(environ, capture)
        with make_server("127.0.0.1", 0, app, handler_class=Quiet) as server:
            metadata={"url":f"http://127.0.0.1:{server.server_port}/plan-inspector/{job}",
                "username":"owner","password":password,"job":job,"fixture_only":True,"worker_started":False}
            (EVIDENCE / "fixture.json").write_text(json.dumps(metadata))
            print(json.dumps(metadata), flush=True)
            try:
                server.serve_forever()
            finally:
                with legacy.tx(False) as cx:
                    summary = {"fixture_only": True, "provider_attempts": len(blocked),
                        "new_runs": cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0],
                        "budget_records": cx.execute("SELECT count(*) FROM budget_records").fetchone()[0]}
                (EVIDENCE / "fixture-summary.json").write_text(json.dumps(summary))
                assert not blocked and summary["new_runs"] == 0 and summary["budget_records"] == 0


if __name__ == "__main__":
    main()

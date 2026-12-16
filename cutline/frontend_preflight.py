"""Qualify built inspector assets through an isolated, real Studio WSGI app.

Only fresh temporary workspace data is supported. This command never starts a
worker, HTTP listener, browser or provider. Its result is asset/route evidence,
not browser or production acceptance.
"""
import argparse
import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest.mock import patch

from .frontend_assets import InspectorBuild, PREFIX


def qualify(*, require_no_node=False):
    from .db import Store
    from .server import Studio, WEB

    if require_no_node and (shutil.which("node") or shutil.which("npm")):
        raise RuntimeError("The production image must not contain the frontend toolchain")
    build = InspectorBuild.open(WEB / "plan-inspector-build")
    inventory = {name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                 for name, data in ((build.script, build.javascript), (build.stylesheet, build.css),
                                    (".vite/manifest.json", build.manifest))}
    environment = {"PATH": os.environ.get("PATH", os.defpath), "CUTLINE_V3_OFFLINE": "1",
                   "CUTLINE_V3_DIRECTOR_JOURNAL": "1", "CUTLINE_ENABLE_LIVE": "0"}
    with TemporaryDirectory(prefix="cutline-inspector-check-") as directory, \
            patch.dict(os.environ, environment, clear=True), \
            patch("socket.socket", side_effect=RuntimeError("Inspector qualification cannot open a socket")):
        store = Store(Path(directory) / "workspace")
        app = Studio(store, "isolated-inspector-fixture")
        credential = "Basic " + base64.b64encode(b"owner:isolated-inspector-fixture").decode()

        def request(path, method="GET", authenticated=True, query=""):
            meta = []
            environ = {"REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": query,
                       "HTTP_AUTHORIZATION": credential if authenticated else "", "HTTP_HOST": "localhost",
                       "wsgi.url_scheme": "http", "wsgi.input": BytesIO(), "CONTENT_LENGTH": "0"}
            result = app(environ, lambda status, headers: meta.extend((int(status.split()[0]), dict(headers))))
            try:
                body = b"".join(result)
            finally:
                close = getattr(result, "close", None)
                if close:
                    close()
            return meta[0], meta[1], body

        def require(condition, message):
            if not condition:
                raise RuntimeError(message)

        with store.tx(False) as connection:
            before = [connection.execute("SELECT count(*) FROM " + name).fetchone()[0]
                      for name in ("runs", "budget_records")]
        status, headers, page = request("/plan-inspector")
        require(status == 200 and build.tags().encode() in page, "The real shell did not serve the built entry")
        require(b'director.js' not in page and b'id="plan-inspector-root"' in page,
                "The inspector and legacy scripts must own separate roots")
        require(headers["Cache-Control"] == "private, no-store" and
                headers["X-Content-Type-Options"] == "nosniff" and
                "default-src 'self'" in headers["Content-Security-Policy"], "The shell lost security headers")
        require(request("/plan-inspector", authenticated=False)[0] == 401, "Anonymous inspector access was allowed")
        require(request("/plan-inspector", query="review_scope=another%2Fdefault")[0] == 409,
                "The shell accepted a mismatched account scope")
        for name, content, kind in ((build.script, build.javascript, "text/javascript; charset=utf-8"),
                                    (build.stylesheet, build.css, "text/css; charset=utf-8")):
            status, headers, body = request(PREFIX + name)
            require(status == 200 and body == content and headers["Content-Type"] == kind,
                    "The actual WSGI asset differs from the checked build")
            require(headers["Cache-Control"] == "private, no-store", "An inspector asset is publicly cached")
            head_status, head_headers, head = request(PREFIX + name, method="HEAD")
            require(head_status == 200 and not head and int(head_headers["Content-Length"]) == len(content),
                    "The asset HEAD contract differs from GET")
            require(request(PREFIX + name, authenticated=False)[0] == 401, "Anonymous built asset access was allowed")
        require(request(PREFIX + "../plan-inspector.html")[0] == 404, "The asset route allowed traversal")
        require(request(PREFIX + "assets/plan-inspector-unknown000.js")[0] == 404, "An unlisted output was served")
        require(request("/director")[0] == 200, "The original plan review was changed")
        app.v3_director_journal_enabled = False
        require(request("/plan-inspector")[0] == 404 and request(PREFIX + build.script)[0] == 404,
                "The feature hold did not hide the pilot")
        with store.tx(False) as connection:
            after = [connection.execute("SELECT count(*) FROM " + name).fetchone()[0]
                     for name in ("runs", "budget_records")]
        require(before == after == [0, 0], "Reading the inspector created work or spending")
    return {"schema": "cutline.frontend-assets-check.v1", "files": inventory,
            "actual_wsgi": True, "provider_requests": 0, "new_runs": 0, "browser_qualified": False,
            "runtime_node_absent_required": require_no_node}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--inventory", type=Path)
    output.add_argument("--compare", type=Path)
    parser.add_argument("--require-no-node", action="store_true")
    args = parser.parse_args()
    result = qualify(require_no_node=args.require_no_node)
    if args.compare:
        with args.compare.open("rb") as stream:
            raw = stream.read(16385)
        if len(raw) > 16384 or json.loads(raw) != result:
            raise RuntimeError("The rebuilt inspector output inventory differs")
    encoded = json.dumps(result, sort_keys=True, indent=2) + "\n"
    if args.inventory:
        with args.inventory.open("x", encoding="utf-8") as stream:
            stream.write(encoded)
    print(encoded, end="")


if __name__ == "__main__":
    main()

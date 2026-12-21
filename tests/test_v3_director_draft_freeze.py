"""Exact stock Studio entry, app-issued synthetic OAuth owner session, no network."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from cutline.db import Store
from cutline.google_accounts import SESSION_COOKIE, TOKEN_URL
from cutline.server import Studio
from cutline.v3.api import API_VERSION, APIError
from cutline.v3.director_draft_freeze import COMMAND, PATH, READ_PATH, RECEIPT_QUERY, disable_for_operator, enroll_for_operator
from cutline.v3.director_duration_proposal import PATH as PREVIEW
from cutline.v3 import director_duration_adopt_frozen as adopt
from cutline.v3.execution import canonical
from test_public_accounts import signed_fixture

# Discover once before the test fixture intentionally clears all environment.
# Use this exact executable for the DOM subprocess, not a fallback PATH.
_discovered_node = shutil.which("node")
_NODE_PATH = str(Path(_discovered_node).resolve()) if _discovered_node else None

_ORIGIN = "https://director-freeze.example.test"
_CLIENT = "director-freeze.apps.googleusercontent.com"
_SUB = "director-freeze-owner"
_ENV = {
    "CUTLINE_PUBLIC_ORIGIN": _ORIGIN, "CUTLINE_GOOGLE_CLIENT_ID": _CLIENT,
    "CUTLINE_GOOGLE_CLIENT_SECRET": "fixture-no-network", "CUTLINE_GOOGLE_OWNER_SUB": _SUB,
    "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_V3_DIRECTOR_JOURNAL": "1",
    "CUTLINE_V3_DIRECTOR_FREEZE": "1", "CUTLINE_V3_DIRECTOR_NATIVE_DURATION_ADOPT": "1",
}
_DRAFT = "d" * 32
_REQUEST = "f" * 32


def request(app, path, method, cookie="", data=None, headers=None, *, raw_data=None, request_stream=None):
    url = urlparse(path)
    raw = raw_data if raw_data is not None else (canonical(data).encode() if data is not None else b"")
    e = {"PATH_INFO": url.path, "QUERY_STRING": url.query, "REQUEST_METHOD": method,
         "HTTP_COOKIE": cookie, "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(raw)),
         "HTTP_ORIGIN": _ORIGIN, "HTTP_X_CUTLINE_INTENT": "studio", "HTTP_X_CUTLINE_WORKSPACE": "default",
         "HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default",
         "wsgi.input": request_stream if request_stream is not None else BytesIO(raw)}
    e.update(headers or {})
    status = []
    body = b"".join(app(e, lambda line, more: status.extend([int(line.split()[0]), dict(more)])))
    code, more = status
    content_type = more["Content-Type"].split(";", 1)[0]
    decoded = json.loads(body) if body and content_type == "application/json" else body or None
    return code, more, decoded


class DirectorDraftFreezeTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch.dict("os.environ", _ENV, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = Store(Path(self.temp.name))
        self.app = Studio(self.root, "fixture-basic-denied-by-freeze")
        status, headers, _ = request(self.app, "/auth/google/start", "GET")
        self.assertEqual(status, 303)
        query = parse_qs(urlparse(headers["Location"]).query)
        state, nonce = query["state"][0], query["nonce"][0]
        now = self.app.accounts._now()
        claims = {"iss": "https://accounts.google.com", "aud": _CLIENT, "sub": _SUB,
                  "nonce": nonce, "iat": now, "exp": now + 500,
                  "email": "owner@example.test", "email_verified": True}
        def offline_transport(url, *, post):
            self.assertEqual(url, TOKEN_URL)
            self.assertEqual(post["redirect_uri"], _ORIGIN + "/auth/google/callback")
            return {"id_token": signed_fixture(claims)}
        with patch.object(self.app.accounts, "_transport", side_effect=offline_transport):
            status, headers, _ = request(self.app, "/auth/google/callback?state=" + state + "&code=fixture",
                                         "GET", headers["Set-Cookie"].split(";", 1)[0])
        self.assertEqual(status, 303)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertTrue(self.cookie.startswith(SESSION_COOKIE + "="))
        self.assertTrue(self.app.accounts.authenticated(self.cookie))
        sample = json.loads((Path(__file__).parent / "fixtures/v3_director/corpus.json").read_text())["cases"][0]
        self.case = sample
        brief = sample["brief"]
        self.snapshot = {"api_version": API_VERSION, "duration_intent": {
            "schema_version": "cutline.duration-intent.v1", "preferred_frames": None,
            "minimum_frames": brief["duration_policy"]["minimum_frames"]},
            "maximum_frames": brief["duration_policy"]["maximum_frames"], "sources": brief["sources"],
            "brief": {k: v for k, v in brief.items() if k not in ("sources", "duration_policy")},
            "response": canonical(sample["candidate"]), "quote_ceiling_cents": None}
        status, _, self.preview = request(self.app, PREVIEW, "POST", self.cookie, self.snapshot)
        self.assertEqual(status, 200, self.preview)
        self.raw = canonical(self.snapshot).encode()
        self.preview_sha = self.preview["preview_digest"]

    def token(self, raw=None, request_id=_REQUEST, preview_sha=None):
        body = self.raw if raw is None else raw
        return ".".join((COMMAND, request_id, _DRAFT, "0", "-",
                         preview_sha or self.preview_sha, sha256(body).hexdigest(), "save-digest-only"))

    def submit(self, *, raw=None, request_id=_REQUEST, headers=None, preview_sha=None):
        body = self.raw if raw is None else raw
        command = self.token(body, request_id, preview_sha)
        return request(self.app, PATH, "POST", self.cookie,
                       headers={"HTTP_X_CUTLINE_DRAFT_COMMAND": command, **(headers or {})}, raw_data=body)

    def counts(self):
        with self.root.tx(False) as cx:
            return tuple(cx.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                         for table in ("v3_runs", "runs", "budget_records", "account_suggestion_spend"))

    def test_refuses_not_enrolled_and_never_selects_or_initializes_another_workspace(self):
        before = self.counts()
        with patch.object(self.app.workspaces, "store", side_effect=AssertionError("must not select a store")):
            self.assertEqual(self.submit()[0], 404)
            with self.root.tx(False) as cx:
                self.assertFalse(cx.execute("SELECT 1 FROM sqlite_master WHERE name GLOB 'v3_private_duration_freeze_*'").fetchall())
            for retired in ("v3_director_freeze_history", "v3_director_native_adopt_binding"):
                with self.subTest(retired=retired):
                    # Synthetic sentinel only; deliberately emulate a retired
                    # experiment without interpreting or touching any real data.
                    with self.root.tx() as cx:
                        cx.execute(f"CREATE TABLE {retired}(witness TEXT NOT NULL)")
                        cx.execute(f"INSERT INTO {retired} VALUES ('keep synthetic evidence')")
                    with self.assertRaises(APIError) as held:
                        enroll_for_operator(self.app)
                    self.assertEqual(held.exception.code, "DIRECTOR_FREEZE_HELD")
                    self.assertEqual(self.submit()[0], 409)
                    with self.root.tx() as cx:
                        self.assertEqual([tuple(r) for r in cx.execute(f"SELECT witness FROM {retired}")],
                                         [("keep synthetic evidence",)])
                        self.assertFalse(cx.execute("SELECT 1 FROM sqlite_master WHERE name GLOB 'v3_private_duration_*'").fetchall())
                        cx.execute(f"DROP TABLE {retired}")
            enroll_for_operator(self.app)
            for origin_headers in ({"HTTP_ORIGIN": "https://other.example.test"},
                                   {"HTTP_AUTHORIZATION": self.app.credential},
                                   {"HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/else"},
                                   {"HTTP_COOKIE": self.cookie + "; reelfurnace-workspace=" + "1" * 32}):
                self.assertEqual(self.submit(headers=origin_headers)[0], 404)
            self.assertEqual(request(self.app, PATH, "GET", self.cookie)[0], 405)
            with patch.object(self.app, "v3_private_duration_freeze_enabled", False):
                self.assertEqual(self.submit()[0], 404)
        self.assertEqual(self.counts(), before)

    def test_same_owner_writer_checks_revoke_and_source_before_write(self):
        enroll_for_operator(self.app)
        before = self.counts()
        modified = canonical({**self.snapshot, "response": self.snapshot["response"] + " "}).encode()
        self.assertEqual(self.submit(raw=modified)[2]["code"], "DIRECTOR_FREEZE_CHANGED")
        from cutline.v3 import director_duration_proposal as proposal
        original = proposal.evaluate
        def evaluate_then_logout(*args):
            result = original(*args)
            self.app.accounts.logout(self.cookie)
            return result
        with patch.object(proposal, "evaluate", side_effect=evaluate_then_logout):
            self.assertEqual(self.submit()[0], 401)
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_private_duration_freeze_history").fetchone()[0], 0)
        self.assertEqual(self.counts(), before)
        disable_for_operator(self.app)
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT enabled FROM v3_private_duration_freeze_policy").fetchone()[0], 0)
        with self.assertRaises(APIError) as held:
            enroll_for_operator(self.app)
        self.assertEqual(getattr(held.exception, "code", None), "DIRECTOR_FREEZE_HELD")

    def test_committed_digest_witness_is_readable_after_fresh_process_without_new_action(self):
        enroll_for_operator(self.app)
        before = self.counts()
        # Stop at the committed WSGI response. Do not give it, or any raw
        # snapshot field, to the separate recovery process.
        status, headers, actual = self.submit()
        self.assertEqual(status, 201, actual)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        d = actual["witness"]
        self.assertIsNone(d["original_intent"]["preferred_frames"])
        self.assertFalse(d["length_adopted"])
        self.assertFalse(d["provider_dispatch_authorized"])
        self.assertEqual(d["planned_frames"], self.preview["planned_frames"])
        self.assertEqual(d["proposed_preferred_frames"], self.preview["proposed_preferred_frames"])
        read = {"api_version": API_VERSION, "schema_version": RECEIPT_QUERY, "request_id": _REQUEST,
                "draft_id": _DRAFT, "preview_digest": self.preview_sha,
                "snapshot_sha256": sha256(self.raw).hexdigest()}
        worker = """import json,sys
from pathlib import Path
from cutline.db import Store
from cutline.server import Studio
from test_v3_director_draft_freeze import request,READ_PATH
packet=json.load(sys.stdin)
app=Studio(Store(Path(packet['root']),require_existing=True), '')
status,_,data=request(app,READ_PATH,'POST',packet['cookie'],packet['read'])
print(json.dumps([status,data]))
"""
        root = Path(__file__).resolve().parent.parent
        finished = subprocess.run([sys.executable, "-c", worker], cwd=root, env={
            **_ENV, "PYTHONPATH": str(root / "tests")}, text=True, capture_output=True, check=True, timeout=20,
            input=json.dumps({"root": str(self.root.root), "cookie": self.cookie, "read": read}))
        self.assertEqual(json.loads(finished.stdout), [200, {**actual, "replayed": True}])
        self.assertEqual(self.submit(request_id="1" * 32)[0], 409)
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_private_duration_freeze_history").fetchone()[0], 1)
        self.assertEqual(self.counts(), before)

    def test_exact_preview_body_limit_does_not_lose_capacity_at_freeze(self):
        enroll_for_operator(self.app)
        before = self.counts()
        # JSON escapes preserve the logical value on both routes. A short
        # multilingual brief marker ensures the actual wire is not ASCII-only.
        supplied = {**self.snapshot, "brief": {**self.snapshot["brief"],
                    "brief": self.snapshot["brief"]["brief"] + ' सुबह "quiet"'}}
        base = canonical(supplied).encode()
        self.assertIn("सुबह".encode(), base)
        self.assertIn(br'\"quiet\"', base)
        exact = base + b" " * (262144 - len(base))
        big = exact + b" "
        self.assertEqual((len(exact), len(big)), (262144, 262145))
        status, _, checked = request(self.app, PREVIEW, "POST", self.cookie, raw_data=exact)
        self.assertEqual(status, 200, checked)
        self.assertEqual(request(self.app, PREVIEW, "POST", self.cookie, raw_data=big)[2]["code"], "REQUEST_SIZE")
        self.assertEqual(self.submit(raw=big, preview_sha=checked["preview_digest"])[2]["code"], "REQUEST_SIZE")
        valid = self.token(exact, preview_sha=checked["preview_digest"])
        class MustNotRead(BytesIO):
            def read(self, *args, **kwargs):
                raise AssertionError("Malformed bounded command must not read the body")
        for bad in (valid + "," + valid, " " + valid, valid.replace(".0.-.", ".00.-."),
                    valid.replace("freeze-v2", "freeze-v1"), "अ" * 320):
            status, _, error = request(self.app, PATH, "POST", self.cookie, raw_data=exact,
                                       headers={"HTTP_X_CUTLINE_DRAFT_COMMAND": bad}, request_stream=MustNotRead(exact))
            self.assertEqual((status, error["code"]), (400, "DIRECTOR_FREEZE_PACKET"))
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_private_duration_freeze_history").fetchone()[0], 0)
        status, _, saved = self.submit(raw=exact, preview_sha=checked["preview_digest"])
        self.assertEqual(status, 201, saved)
        self.assertEqual(saved["snapshot_sha256"], sha256(exact).hexdigest())
        self.assertFalse(saved["witness"]["length_adopted"])
        reordered_bytes = b" " + exact[:-1]
        self.assertEqual(self.submit(raw=reordered_bytes, preview_sha=checked["preview_digest"],
                         headers={"HTTP_X_CUTLINE_DRAFT_COMMAND": valid})[2]["code"], "DIRECTOR_FREEZE_CHANGED")
        self.assertEqual(self.submit(raw=reordered_bytes, preview_sha=checked["preview_digest"])[2]["code"],
                         "DIRECTOR_FREEZE_REPLAY")
        self.assertEqual(self.counts(), before)

    def test_explicit_adoption_stores_29s_without_import_or_changing_original_preference(self):
        before = self.counts()
        status, _, no_action = request(self.app, "/director", "GET", self.cookie)
        self.assertEqual(status, 200)
        self.assertNotIn(b'name="director-duration-actions"', no_action)
        enroll_for_operator(self.app)
        self.assertFalse(adopt.available(self.app, self.cookie))
        with patch.object(self.app, "v3_director_duration_adopt_enabled", False):
            with self.assertRaises(APIError):
                adopt.enroll_for_operator(self.app)
        epoch = adopt.enroll_for_operator(self.app)
        self.assertEqual(adopt.available(self.app, self.cookie), epoch)
        self.assertIn(('name="director-duration-authority-epoch" content="' + epoch + '"').encode(),
                      request(self.app, "/director", "GET", self.cookie)[2])
        page_status, page_headers, page = request(self.app, "/director", "GET", self.cookie)
        self.assertEqual(page_status, 200)
        self.assertIn(b'name="director-duration-actions" content="on"', page)
        self.assertEqual(page_headers["Cache-Control"], "private, no-store")
        self.assertEqual(int(page_headers["Content-Length"]), len(page))
        self.assertIn("frame-ancestors 'none'", page_headers["Content-Security-Policy"])
        cross_status, cross_headers, cross_page = request(self.app, "/director", "GET", self.cookie,
                                                         headers={"HTTP_ORIGIN":"https://unrelated.example.test"})
        self.assertEqual(cross_status, 200)
        self.assertEqual(cross_headers["Content-Security-Policy"], page_headers["Content-Security-Policy"])
        self.assertNotIn(b'name="director-duration-actions"', cross_page)
        self.assertEqual(request(self.app, "/director", "GET")[0], 401)

        candidate = json.loads(self.snapshot["response"])
        candidate["manifest"]["duration_policy"]["target_frames"] = 870
        raw = canonical({**self.snapshot, "response": canonical(candidate)}).encode()
        status, _, checked = request(self.app, PREVIEW, "POST", self.cookie, raw_data=raw)
        self.assertEqual(status, 200, checked)
        self.assertEqual((checked["requested_preferred_frames"], checked["proposed_preferred_frames"],
                          checked["planned_frames"]), (None, 870, 900))
        status, _, frozen = self.submit(raw=raw, preview_sha=checked["preview_digest"])
        self.assertEqual(status, 201, frozen)
        self.assertFalse(frozen["witness"]["length_adopted"])
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_duration_adoption_receipts").fetchone()[0], 0)

        packet = {"api_version": API_VERSION, "schema_version": adopt.ACTION_SCHEMA, "request_id": "a" * 32,
                  "draft_id": _DRAFT, "freeze_request_id": _REQUEST, "generation": 1, "authority_epoch": epoch,
                  "preview_digest": frozen["preview_digest"], "snapshot_sha256": frozen["snapshot_sha256"],
                  "witness_sha256": frozen["witness_sha256"], "confirmed_use_proposed_length": True}
        self.assertEqual(request(self.app, adopt.PATH, "POST", self.cookie,
                         {**packet, "confirmed_use_proposed_length": False})[0], 400)
        self.assertEqual(request(self.app, adopt.PATH, "POST", self.cookie,
                         {**packet, "proposed_preferred_frames": 900})[0], 400)
        history = {k: v for k, v in packet.items() if k != "confirmed_use_proposed_length"}
        missing_status, _, missing = request(self.app, adopt.READ_PATH, "POST", self.cookie, history)
        self.assertEqual((missing_status, missing["code"]), (404, "DIRECTOR_ADOPTION_EMPTY"))
        self.assertNotIn("outcome", missing)
        self.assertEqual(request(self.app, adopt.PATH, "POST", self.cookie, {**packet, "authority_epoch": "0" * 32})[0], 404)
        status, _, saved = request(self.app, adopt.PATH, "POST", self.cookie, packet)
        self.assertEqual(status, 201, saved)
        r = saved["receipt"]
        self.assertEqual(r["adopted_preferred_frames"], 870)
        self.assertEqual(r["binding"]["planned_frames"], 900)
        self.assertIsNone(r["binding"]["original_intent"]["preferred_frames"])
        self.assertFalse(r["import_started"])
        self.assertFalse(r["provider_dispatch_authorized"])
        competing = {**packet, "request_id": "b" * 32}
        result_status, headers, proved = request(self.app, adopt.PATH, "POST", self.cookie, competing)
        self.assertEqual((result_status, proved["schema_version"]), (200, adopt.TERMINAL_SCHEMA))
        self.assertEqual(headers["X-Cutline-Review-Scope"], "owner/default")
        self.assertEqual(proved["request_id"], competing["request_id"])
        self.assertEqual(proved["authority_epoch"], epoch)
        self.assertEqual(request(self.app, adopt.READ_PATH, "POST", self.cookie,
                         {**history, "request_id": competing["request_id"]})[2], proved)
        with patch.object(adopt, "_exact_policy", return_value="1" * 64):
            self.assertIsNone(adopt.available(self.app, self.cookie))
            self.assertEqual(adopt.available(self.app, self.cookie, read=True), epoch)
            self.assertEqual(request(self.app, adopt.PATH, "POST", self.cookie, packet)[0], 409)
            self.assertEqual(request(self.app, adopt.READ_PATH, "POST", self.cookie, history)[2], {**saved, "replayed": True})
        adopt.disable_for_operator(self.app)
        self.assertIn(b'name="director-duration-actions" content="read"', request(self.app, "/director", "GET", self.cookie)[2])
        self.assertEqual(request(self.app, adopt.PATH, "POST", self.cookie, packet)[0], 409)
        self.assertEqual(request(self.app, adopt.READ_PATH, "POST", self.cookie, history)[2], {**saved, "replayed": True})
        with self.assertRaises(adopt.compiler.DurationAdoptionError) as cannot_replace:
            adopt.enroll_for_operator(self.app)
        self.assertEqual(cannot_replace.exception.code, "ADOPTION_STORAGE_HELD")
        worker = """import json,sys
from pathlib import Path
from cutline.db import Store
from cutline.server import Studio
from cutline.v3.director_duration_adopt_frozen import READ_PATH
from test_v3_director_draft_freeze import request
packet=json.load(sys.stdin)
app=Studio(Store(Path(packet['root']),require_existing=True), '')
status,_,data=request(app,READ_PATH,'POST',packet['cookie'],packet['read'])
print(json.dumps([status,data]))
"""
        root = Path(__file__).resolve().parent.parent
        finished = subprocess.run([sys.executable, "-c", worker], cwd=root, env={
            **_ENV, "PYTHONPATH": str(root / "tests")}, text=True, capture_output=True, check=True, timeout=20,
            input=json.dumps({"root": str(self.root.root), "cookie": self.cookie, "read": history}))
        self.assertEqual(json.loads(finished.stdout), [200, {**saved, "replayed": True}])
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_private_duration_freeze_history").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_duration_adoption_receipts").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_private_duration_adopt_binding").fetchone()[0], 1)
        self.assertEqual(self.counts(), before)

    @skipUnless(_NODE_PATH, "Node required for the software DOM harness")
    def test_same_page_exact_replay_and_after_restart_readback(self):
        enroll_for_operator(self.app)
        epoch = adopt.enroll_for_operator(self.app)
        before = self.counts()
        stock_status, stock_headers, stock = request(self.app, "/api/v3/director/jobs", "GET", self.cookie)
        self.assertEqual(stock_status, 200, "stock Director journal remains readable after private enrollment")
        self.assertEqual(stock_headers["X-Cutline-Review-Scope"], "owner/default")
        self.assertEqual(stock["scope"], {"account_id":"owner","workspace_id":"default"})
        self.assertEqual(stock["jobs"], [])
        self.assertEqual(self.submit(headers={"HTTP_X_CUTLINE_DURATION_AUTHORITY": "0" * 32})[0], 404)
        child = subprocess.Popen([_NODE_PATH, "tests/director-ui.cjs", "native_duration_exact_retry"],
                                 cwd=Path(__file__).resolve().parent.parent,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        replies = []
        done = False
        deadline, buf = time.monotonic() + 40, b""
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(child.stdout, selectors.EVENT_READ)
                while time.monotonic() < deadline:
                    if b"\n" not in buf:
                        if not ready.select(min(0.5, max(0, deadline - time.monotonic()))):
                            continue
                        block = os.read(child.stdout.fileno(), 65536)
                        if not block:
                            break
                        buf += block
                        if b"\n" not in buf:
                            continue
                    raw, buf = buf.split(b"\n", 1)
                    message = json.loads(raw)
                    if message.get("done"):
                        done = True
                        break
                    control = message.get("control")
                    if control in ("fixture", "nativeDuration"):
                        code, headers, body = 200, {}, self.case if control == "fixture" else {"epoch": epoch}
                    else:
                        self.assertIsNone(control)
                        path = message["path"]
                        self.assertTrue(path.startswith("/api/v3/director/"), path)
                        incoming = {"HTTP_" + key.replace("-", "_").upper(): value
                                    for key, value in message["headers"].items() if key != "Content-Type"}
                        encoded = (message.get("body") or "").encode()
                        code, headers, body = request(self.app, path, message["method"], self.cookie,
                                                      headers=incoming, raw_data=encoded)
                        replies.append((path, code))
                        if path == "/api/v3/director/jobs":
                            # Fail at the actual stock bridge boundary instead
                            # of reducing an auth/scope failure to a DOM timeout.
                            self.assertEqual(code, 200, "stock /jobs transport status")
                            self.assertEqual(headers.get("X-Cutline-Workspace"), "default")
                            self.assertEqual(headers.get("X-Cutline-Review-Scope"), "owner/default")
                            self.assertEqual(body.get("api_version"), API_VERSION)
                            self.assertEqual(body.get("scope"), {"account_id":"owner","workspace_id":"default"})
                    child.stdin.write((json.dumps({"id": message["id"], "status": code,
                                                    "headers": headers, "body": json.dumps(body)}) + "\n").encode())
                    child.stdin.flush()
            if child.poll() is None and not done:
                child.kill()
            child.wait(timeout=3)
            self.assertEqual(child.returncode, 0, child.stderr.read().decode())
            self.assertTrue(done)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
            for stream in (child.stdin, child.stdout, child.stderr):
                stream.close()
        self.assertEqual([code for path, code in replies if path == PATH], [201])
        self.assertEqual([code for path, code in replies if path == READ_PATH], [404, 404])
        self.assertEqual([code for path, code in replies if path == adopt.PATH], [201, 200])
        self.assertEqual([code for path, code in replies if path == adopt.READ_PATH], [200])
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_private_duration_freeze_history").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_duration_adoption_receipts").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_private_duration_adopt_binding").fetchone()[0], 1)
        self.assertEqual(self.counts(), before)

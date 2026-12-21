"""Hosted, fresh-process native Chrome proof; never imported by ordinary CI.

Run only on a disposable hosted machine with non-root, loopback-only
networking, disposable HOME, Chrome/ChromeDriver, OpenSSL, and certutil.
Network isolation is not mount or filesystem isolation. No provider, real
account or browser certificate bypass. No CI workflow changes.
"""
from collections import Counter
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import selectors
import secrets
import shutil
import socket
import sqlite3
import ssl
import stat
import subprocess
import sys
import tempfile
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import build_opener, ProxyHandler, Request
from wsgiref.simple_server import make_server

if not __debug__ or sys.flags.optimize:
    raise SystemExit("The hosted fixture requires normal Python with assertions enabled.")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from cutline.db import Store
from cutline.google_accounts import SESSION_COOKIE, TOKEN_URL
from cutline.server import Quiet, Studio
from cutline.v3 import director_draft_freeze as freeze, director_duration_adopt_frozen as adopt
from cutline.v3.director_duration_proposal import PATH as PREVIEW
from cutline.v3.execution import digest_json
from tools.review_export_browser import _click, _wait
from test_public_accounts import signed_fixture
from tools.workspace_names_browser import prepare_local_cert

CLIENT = "cutline-native-duration.apps.googleusercontent.com"
SUB = "cutline-native-duration-fixture-owner"
BOOTSTRAP = "/__native_duration_fixture_signin"
PARENT_MARKER = ".duration-synthetic-owner"
DATA_MARKER = ".duration-synthetic-database"
FIXTURE_MODE = "cutline.native-duration-disposable-host.v1"
CANONICAL = "v3_duration_adoption_receipts"
# Observed execution/ledger state of the disposable owner's studio.sqlite3.
# Enrollment rows and the three expected Freeze/adoption rows are separately
# verified. This is not an inventory of arbitrary files or all DB metadata.
TRACKED = (
    "runs", "steps", "submissions", "events", "replaced_attempts",
    "replaced_narration_attempts", "replaced_script_attempts",
    "admission_slots", "admission_requests", "admission_events",
    "v3_director_contexts", "v3_director_jobs", "v3_director_intents", "v3_director_responses",
    "v3_director_assessments", "v3_director_results", "v3_plan_lineage_admissions",
    "v3_plan_lineage_plans", "v3_plan_lineage_edits", "v3_api_plans", "v3_timing_plans",
    "v3_runs", "v3_nodes", "v3_attempts", "v3_execution_revisions", "v3_assets", "v3_events",
    "v3_review_sessions", "v3_review_decisions", "v3_review_evidence", "worker_health_events",
    "v3_provider_attempts", "v3_provider_events", "topic_suggestion_attempts",
    "budget_records", "account_suggestion_spend",
    "v3_spend_reservations", "v3_spend_events", "v3_spend_evidence", "v3_spend_holds",
)
SHA = re.compile(r"[a-f0-9]{64}")
VNAME = re.compile(r"[0-9]+(?:\.[0-9]+){2,3}")
ACTION = {"PREVIEW": PREVIEW, "FREEZE": freeze.PATH, "ADOPT": adopt.PATH, "RECEIPT": adopt.READ_PATH}


# Fixed diagnostic vocabulary: the persistent job never receives a raw
# exception, WSGI request, cookie, URL, browser log or other fixture detail.
_DIAGNOSTIC_STAGES = {
    "runner": {"namespace", "local_tls", "fresh_worker", "chrome_driver_lookup",
               "chrome_driver_spawn", "chrome_driver_readiness", "chrome_session",
               "chrome_session_http_error", "chrome_session_timeout", "chrome_session_transport",
               "chrome_version", "chrome_initial_cdp", "stock_page",
               "preview_authority", "preview_fixture", "preview_fields", "preview_toggle_keyboard",
               "preview_toggle_checked", "preview_command_keyboard", "preview_result",
               "preview_fields_rejected", "preview_text", "preview_freeze_ready",
               "freeze_dispatch", "exact_freeze_retry", "adoption_disconnect",
               "reopen_worker", "receipt_after_reload", "network_observer"},
    "worker": {"namespace", "data_guard", "bootstrap_app", "owner_session", "before_enrollment_jobs",
               "private_enrollment", "after_enrollment_jobs", "reopen_authority", "stock_jobs_request",
               "other_fixture_request", "preview_post_method_or_path", "preview_post_origin",
               "preview_post_auth_header", "preview_post_scope", "preview_post_session",
               "preview_post_body", "preview_app_call", "preview_app_auth_status",
               "preview_app_unavailable", "preview_app_other_refusal", "preview_app_scope",
               "preview_app_contract", "serve"},
}
_ROLE, _PHASE = "runner", "namespace"
_DIAGNOSED = False


def _stage(stage):
    global _PHASE
    assert stage in _DIAGNOSTIC_STAGES[_ROLE]
    _PHASE = stage


def _diagnose(stage=None):
    global _DIAGNOSED
    phase = _PHASE if stage is None else stage
    if not _DIAGNOSED and phase in _DIAGNOSTIC_STAGES[_ROLE]:
        _DIAGNOSED = True
        print(f"NATIVE_DURATION_PHASE:{_ROLE}:{phase}", file=sys.stderr, flush=True)


def require_namespace():
    if os.geteuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("Requires a disposable hosted machine and non-root loopback-only network namespace.")


def private_identity(path, *, directory):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or info.st_uid != os.geteuid()
            or (info.st_mode & 0o077) != 0 or info.st_nlink != 1 and not directory):
        raise RuntimeError("Expected an owned, private synthetic fixture object.")
    return [info.st_dev, info.st_ino]


def write_marker(path, data):
    wire = json.dumps(data, sort_keys=True, separators=(",",":")).encode("ascii")
    assert len(wire) <= 4096
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600),"wb") as target:
        target.write(wire)
        target.flush()
        os.fsync(target.fileno())


def read_marker(path):
    # Open the ordinary private marker without following symlinks. Check the
    # descriptor we actually read and cap the format before decoding.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),"rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or not 1 <= info.st_size <= 4096):
            raise RuntimeError("Expected a private synthetic fixture marker.")
        raw = source.read(4097)
        assert len(raw) == info.st_size
    return json.loads(raw)


def fixture_token(home, parent_pid):
    if (home.absolute() != home.resolve() or not home.name.startswith("cutline-native-duration-")
            or home.parent != Path("/tmp").resolve()):
        raise RuntimeError("The native fixture accepts only its disposable temporary directory.")
    return {"mode":FIXTURE_MODE,"pid":parent_pid,"uid":os.geteuid(),"home":str(home),
            "home_identity":private_identity(home,directory=True)}


def fixture_database(home, *, fresh):
    expected = fixture_token(home,os.getppid())
    parent = read_marker(home/PARENT_MARKER)
    nonce = parent.get("nonce","")
    if not isinstance(nonce,str) or not SHA.fullmatch(nonce) or parent != {**expected,"nonce":nonce}:
        raise RuntimeError("The native duration worker must be launched directly by its synthetic fixture parent.")
    root = home/"studio"
    if fresh:
        if os.path.lexists(root):
            raise RuntimeError("Refusing to initialize over any existing data root.")
    else:
        expected_database = {**parent,"root":str(root),"root_identity":private_identity(root,directory=True),
                             "db_identity":private_identity(root/"studio.sqlite3",directory=False)}
        if read_marker(root/DATA_MARKER) != expected_database:
            raise RuntimeError("Refusing to reopen data outside this exact synthetic fixture.")
    return root,parent


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=4)


class _FixtureErrorSink:
    def write(self, text):
        return len(text)

    def flush(self):
        pass


class FixtureTransport(Quiet):
    """Close only this request's loopback connection before WSGI sends headers."""
    def get_stderr(self):
        # Suppress WSGI traceback output without changing its HTTP response.
        # The surrounding observer emits the fixed phase token instead.
        return _FixtureErrorSink()

    def get_environ(self):
        env = super().get_environ()
        def disconnect():
            self.connection.shutdown(socket.SHUT_RDWR)
            # Standard wsgiref treats this as a disconnected transport and
            # returns without emitting an error response.
            raise ConnectionResetError("Fixture intentionally closed before HTTP response")
        env["cutline.test.disconnect"] = disconnect
        return env


def home_env(home):
    return {"HOME":str(home), "PATH":os.defpath, "LANG":"C.UTF-8", "PYTHONDONTWRITEBYTECODE":"1",
            "CUTLINE_ENABLE_LIVE":"0", "CUTLINE_V3_OFFLINE":"1", "CUTLINE_PUBLIC_SIGNUP":"0",
            "CUTLINE_V3_REVIEW_UI":"1", "CUTLINE_V3_DIRECTOR_JOURNAL":"1",
            "CUTLINE_V3_DIRECTOR_FREEZE":"1", "CUTLINE_V3_DIRECTOR_NATIVE_DURATION_ADOPT":"1",
            "CUTLINE_GOOGLE_CLIENT_ID":CLIENT, "CUTLINE_GOOGLE_OWNER_SUB":SUB,
            "CUTLINE_GOOGLE_CLIENT_SECRET":"offline-fixture-never-sent"}


def fixture_owner_cookie(app, origin):
    """Use real OAuth start/callback and app issuance; token transport is synthetic."""
    def get(path, supplied=""):
        target = urlsplit(path)
        response = []
        content = app({"REQUEST_METHOD":"GET", "PATH_INFO":target.path, "QUERY_STRING":target.query,
                       "HTTP_COOKIE":supplied, "wsgi.input":BytesIO(b"")},
                      lambda status, headers: response.append((status, dict(headers))))
        try:
            b"".join(content)
        finally:
            if hasattr(content,"close"):
                content.close()
        status, headers = response[0]
        assert status.startswith("303 ")
        return headers
    headers = get("/auth/google/start")
    query = parse_qs(urlsplit(headers["Location"]).query)
    state, nonce = query["state"][0], query["nonce"][0]
    now = app.accounts._now()
    def local_transport(url, *, post):
        assert url == TOKEN_URL and post["redirect_uri"] == origin + "/auth/google/callback"
        return {"id_token":signed_fixture({"iss":"https://accounts.google.com", "aud":CLIENT,
                  "sub":SUB, "nonce":nonce, "iat":now, "exp":now+500,
                  "email":"native-duration-owner@example.test", "email_verified":True})}
    with patch.object(app.accounts,"_transport",side_effect=local_transport) as transport:
        callback = get("/auth/google/callback?state=" + state + "&code=synthetic",
                       headers["Set-Cookie"].split(";",1)[0])
        assert transport.call_count == 1
    cookie = callback["Set-Cookie"]
    assert cookie.startswith(SESSION_COOKIE+"=")
    assert all(part in cookie for part in ("; Secure", "; HttpOnly", "; SameSite=Lax"))
    assert app.accounts.authenticated(cookie.split(";",1)[0])
    return cookie


def checked_stock_jobs(app, environ):
    # Only inspect the genuine authenticated stock response; do not mint a
    # capability or mutate a saved record to make the fixture pass.
    assert app.accounts.authenticated(environ.get("HTTP_COOKIE", ""))
    meta = []
    result = app(environ, lambda status, headers: meta.append((status, headers)))
    try:
        body = b"".join(result)
    finally:
        if hasattr(result, "close"):
            result.close()
    status, headers = meta[0]
    hdr = dict(headers)
    assert status.startswith("200 ") and hdr["X-Cutline-Review-Scope"] == "owner/default"
    assert hdr["X-Cutline-Workspace"] == "default" and hdr["Cache-Control"] == "private, no-store"
    actual = json.loads(body)
    assert actual["api_version"] == "cutline.api.v3"
    assert actual["scope"] == {"account_id":"owner","workspace_id":"default"} and actual["jobs"] == []
    return status, headers, body


def warm_stock_director(app, cookie):
    """The optional ledger cannot initialize core app/Director tables."""
    checked_stock_jobs(app, {"REQUEST_METHOD":"GET","PATH_INFO":"/api/v3/director/jobs","QUERY_STRING":"",
                             "HTTP_COOKIE":cookie.split(";",1)[0],"HTTP_X_CUTLINE_WORKSPACE":"default",
                             "HTTP_X_CUTLINE_REVIEW_SCOPE":"owner/default","wsgi.input":BytesIO(b"")})


def stock_browser_reads(home):
    path = home / "stock-jobs-observed.jsonl"
    if not path.exists():
        return []
    assert path.stat().st_size <= 4096
    return [json.loads(line) for line in path.read_text().splitlines()]


def snapshot_observed_rows(root):
    """Do not instantiate/mutate another app just to inspect fixture counts."""
    cx = sqlite3.connect((root / "studio.sqlite3").as_uri() + "?mode=ro", uri=True)
    try:
        cx.execute("BEGIN")
        tables = {r[0] for r in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # Preserve absence rather than treating table creation as unchanged.
        # Compare bounded in-memory row multisets, not only final counts. Do
        # not emit their content. This is a strict empty synthetic fixture:
        # an unexpected table with >64 rows fails rather than truncating.
        snapshot = {}
        for table in TRACKED:
            if table not in tables:
                snapshot[table] = None
            else:
                rows = cx.execute("SELECT * FROM "+table+" LIMIT 65").fetchall()
                assert len(rows) <= 64, "Disposable fixture observation limit exceeded"
                snapshot[table] = Counter(rows)
        return snapshot
    finally:
        cx.close()


def stored_adoption(root):
    cx = sqlite3.connect((root / "studio.sqlite3").as_uri() + "?mode=ro", uri=True)
    try:
        cx.execute("BEGIN")
        assert cx.execute("SELECT count(*) FROM v3_private_duration_freeze_history").fetchone() == (1,)
        saved, = cx.execute("SELECT request_id,receipt_sha256,document_json FROM " + CANONICAL).fetchall()
        native, = cx.execute("SELECT request_id,receipt_sha256 FROM v3_private_duration_adopt_binding").fetchall()
        assert native == saved[:2]
        doc = json.loads(saved[2])
        assert digest_json(doc) == saved[1] and SHA.fullmatch(saved[1])
        return doc, saved[1]
    finally:
        cx.close()


def append_trace(home, row):
    # Metadata/digests only. No cookie, source, raw body, or OAuth value is logged.
    with (home / "trace.jsonl").open("a", encoding="utf-8") as target:
        target.write(json.dumps(row, separators=(",", ":")) + "\n")


def trace(home):
    path = home / "trace.jsonl"
    if not path.exists():
        return []
    assert path.stat().st_size <= 32_768
    return [json.loads(line) for line in path.read_text().splitlines()]


def worker(home, port, fresh):
    global _ROLE
    _ROLE = "worker"
    _stage("namespace")
    require_namespace()
    os.umask(0o077)
    _stage("data_guard")
    root,parent = fixture_database(home,fresh=fresh)
    inv = [PREVIEW, freeze.PATH, freeze.PATH, adopt.PATH] if fresh else [adopt.READ_PATH]
    edits = 0
    bootstrap_cookie = None
    bootstrapped = False
    scope_ok = True
    label = "first" if fresh else "restarted"
    def fn(environ, start):
        nonlocal edits, bootstrapped, bootstrap_cookie, scope_ok
        path, method = environ["PATH_INFO"], environ["REQUEST_METHOD"]
        def reply(status, body=b"", headers=()):
            start(status, [("Content-Type","application/json"), ("Cache-Control","no-store"),
                           ("Content-Length",str(len(body))), *headers])
            return [body]
        if (fresh and not bootstrapped and path == BOOTSTRAP and method == "GET"
                and not environ.get("QUERY_STRING") and bootstrap_cookie is not None):
            bootstrapped = True
            cookie, bootstrap_cookie = bootstrap_cookie, None
            return reply("303 See Other", headers=[("Location","/director"), ("Set-Cookie",cookie)])
        if method == "GET" and path == "/api/v3/director/jobs":
            status, headers, body = checked_stock_jobs(app,environ)
            # Keep genuine browser setup/reload reads out of the POST trace.
            prior_reads = stock_browser_reads(home)
            assert len(prior_reads) < 32
            with (home/"stock-jobs-observed.jsonl").open("a",encoding="utf-8") as observed:
                observed.write(json.dumps({"phase":label,"owned_stock_jobs":200})+"\n")
            start(status,headers)
            return [body]
        if method in {"GET","HEAD"}:
            return app(environ,start)
        expected_preview = fresh and edits == 0
        refusal = None
        if method != "POST" or edits >= len(inv) or path != inv[edits]:
            refusal = "preview_post_method_or_path"
        elif environ.get("HTTP_ORIGIN") != origin:
            refusal = "preview_post_origin"
        elif environ.get("HTTP_AUTHORIZATION"):
            refusal = "preview_post_auth_header"
        elif (environ.get("HTTP_X_CUTLINE_REVIEW_SCOPE") != "owner/default"
              or environ.get("HTTP_X_CUTLINE_WORKSPACE") != "default"):
            refusal = "preview_post_scope"
        elif not app.accounts.authenticated(environ.get("HTTP_COOKIE", "")):
            refusal = "preview_post_session"
        if refusal:
            if expected_preview:
                _diagnose(refusal)
            scope_ok = False
            append_trace(home,{"phase":label,"unexpected_post":True})
            return reply("405 Method Not Allowed")
        try:
            raw_length = environ.get("CONTENT_LENGTH","")
            assert raw_length.isdecimal() and 1 <= int(raw_length) <= 262144
            body = environ["wsgi.input"].read(int(raw_length))
            assert len(body) == int(raw_length)
        except Exception:
            if expected_preview:
                _diagnose("preview_post_body")
            raise
        row = {"phase":label, "path":path, "body_sha256":sha256(body).hexdigest()}
        if path == freeze.PATH:
            command = environ.get("HTTP_X_CUTLINE_DRAFT_COMMAND","")
            assert freeze._COMMAND.fullmatch(command)
            assert environ.get(freeze._NATIVE_EPOCH_HEADER) == epoch
            row["command_sha256"] = sha256(command.encode("ascii")).hexdigest()
        edits += 1
        if fresh and edits == 2:
            # The first Freeze never reaches the app. A transport interruption
            # does not enable a new ID or cause an automatic replay.
            append_trace(home,{**row,"app_status":None,"visible_status":None,"transport_closed":True})
            environ["cutline.test.disconnect"]()
            raise AssertionError("Transport interruption did not stop the unsent Freeze")
        response = []
        try:
            data = app({**environ,"wsgi.input":BytesIO(body)},lambda status,hdr:response.append((status,hdr)))
            try:
                result = b"".join(data)
            finally:
                if hasattr(data,"close"):
                    data.close()
            status, headers = response[0]
            code = int(status.split()[0])
        except Exception:
            if expected_preview:
                _diagnose("preview_app_call")
            raise
        if expected_preview and code != 200:
            _diagnose("preview_app_auth_status" if code in {401,403} else
                      "preview_app_unavailable" if code == 404 else "preview_app_other_refusal")
        assert code == (200 if path in (PREVIEW,adopt.READ_PATH) else 201)
        row["app_status"] = row["visible_status"] = code
        if expected_preview:
            hdr = dict(headers)
            if (hdr.get("X-Cutline-Workspace") != "default"
                    or hdr.get("X-Cutline-Review-Scope") != "owner/default"):
                _diagnose("preview_app_scope")
                raise AssertionError("The genuine preview response did not bind the synthetic owner scope.")
        try:
            proof = json.loads(result)
            if expected_preview:
                assert proof["scope"] == {"account_id":"owner","workspace_id":"default"}
                assert proof["api_version"] == "cutline.api.v3"
                assert proof["schema_version"] == "cutline.director-duration-proposal.v1"
                assert proof["fps"] == 30 and proof["length_adopted"] is False
                assert proof["provider_dispatch_authorized"] is False
                assert (proof["requested_preferred_frames"],proof["proposed_preferred_frames"],
                        proof["planned_frames"]) == (None,870,900)
                assert SHA.fullmatch(proof["preview_digest"])
        except Exception:
            if expected_preview:
                _diagnose("preview_app_contract")
            raise
        if path in (adopt.PATH,adopt.READ_PATH):
            doc, canonical_sha = stored_adoption(root)
            assert proof["receipt"] == doc and proof["receipt_sha256"] == canonical_sha
            assert proof["authority_epoch"] == epoch and scope_ok
            row["receipt_sha256"] = canonical_sha
            row["replayed"] = proof["replayed"]
            if path == adopt.PATH:
                assert proof["replayed"] is False
                # Already committed 201 + matching stored row. Close before
                # handing any HTTP response bytes or headers to wsgiref.
                append_trace(home,{**row,"visible_status":None,"transport_closed":True})
                environ["cutline.test.disconnect"]()
                raise AssertionError("Transport interruption did not stop the committed response")
            assert proof["replayed"] is True
        append_trace(home,row)
        start(status,headers)
        return [result]

    def dispatch_observed(environ, start):
        try:
            return fn(environ, start)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            # Intentionally interrupted loopback connections are observations,
            # not fixture failures. Preserve the actual socket behavior.
            raise
        except Exception:
            _diagnose("stock_jobs_request" if environ.get("PATH_INFO") == "/api/v3/director/jobs"
                      else "other_fixture_request")
            raise

    _stage("bootstrap_app")
    with make_server("127.0.0.1",port,dispatch_observed,handler_class=FixtureTransport) as server:
        origin = "https://127.0.0.1:" + str(server.server_port)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(home / "names.crt",home / "names.key")
        server.socket = tls.wrap_socket(server.socket,server_side=True)
        with patch.dict(os.environ,{**home_env(home),"CUTLINE_PUBLIC_ORIGIN":origin},clear=True):
            app = Studio(Store(root,require_existing=not fresh),None)
            assert app.accounts.login_enabled and app.credential is None
            assert app.worker is None and app.supervisor is None and not app.live.deployment_enabled
            if fresh:
                _stage("owner_session")
                bootstrap_cookie = fixture_owner_cookie(app,origin)
                _stage("before_enrollment_jobs")
                warm_stock_director(app,bootstrap_cookie)
                _stage("private_enrollment")
                freeze.enroll_for_operator(app)  # Disposable synthetic database only.
                epoch = adopt.enroll_for_operator(app)
                _stage("after_enrollment_jobs")
                warm_stock_director(app,bootstrap_cookie)
                write_marker(root/DATA_MARKER,{**parent,"root":str(root),
                    "root_identity":private_identity(root,directory=True),
                    "db_identity":private_identity(root/"studio.sqlite3",directory=False)})
            else:
                _stage("reopen_authority")
                with app.store.tx(False) as cx:
                    epoch = adopt._policy_row(cx,app.accounts)["epoch"]  # Read existing policy only, no enroll.
            print(json.dumps({"pid":os.getpid(),"port":server.server_port}),flush=True)
            _stage("serve")
            server.serve_forever(poll_interval=.1)


def start_worker(stack, home, port, mode):
    proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker",
                             str(home), str(port), mode], env=home_env(home),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    stack.callback(stop,proc)
    stack.callback(proc.stdout.close)
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout,selectors.EVENT_READ)
        assert selector.select(12), "Fixture server did not report readiness"
        view = json.loads(proc.stdout.readline(1024))
    assert view["pid"] == proc.pid and 0 < view["port"] < 65536
    return proc,view["port"]


def launch_chrome(stack, home, chrome, driver):
    _stage("chrome_driver_spawn")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen([driver,"--port="+str(port)],stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    stack.callback(stop,proc)
    client = build_opener(ProxyHandler({}))
    def command(path, value=None, method=None):
        wire = None if value is None else json.dumps(value).encode()
        req = Request("http://127.0.0.1:"+str(port)+path,data=wire,method=method,
                      headers={"Content-Type":"application/json"})
        with client.open(req,timeout=12) as response:
            return json.load(response)["value"]
    def ready():
        assert proc.poll() is None, "ChromeDriver exited during startup"
        try:
            return command("/status")["ready"]
        except OSError:
            return False
    _stage("chrome_driver_readiness")
    _wait(ready,"native Chrome driver",seconds=8)
    _stage("chrome_session")
    # Use the same ChromeDriver launch shape as hosted Saved Reader, within
    # the same strict outer loopback-only namespace and a fresh private HOME.
    # Keep explicit certificate verification and performance-event recording.
    try:
        session = command("/session",{"capabilities":{"alwaysMatch":{"browserName":"chrome",
            "acceptInsecureCerts":False,"goog:loggingPrefs":{"performance":"ALL"},
            "goog:chromeOptions":{"binary":chrome,"args":["--headless=new","--disable-background-networking",
                "--disable-sync","--no-first-run","--user-data-dir="+str(home/"profile")]}}}})
    except HTTPError:
        _stage("chrome_session_http_error")
        raise
    except TimeoutError:
        _stage("chrome_session_timeout")
        raise
    except URLError as err:
        _stage("chrome_session_timeout" if isinstance(err.reason, TimeoutError) else "chrome_session_transport")
        raise
    except OSError:
        _stage("chrome_session_transport")
        raise
    api = "/session/"+session["sessionId"]
    stack.callback(lambda: command(api,method="DELETE"))
    _stage("chrome_version")
    version = session["capabilities"]["browserVersion"]
    assert type(version) is str and VNAME.fullmatch(version)
    assert session["capabilities"]["acceptInsecureCerts"] is False
    def cdp(command_name, **params):
        return command(api+"/goog/cdp/execute",{"cmd":command_name,"params":params})
    def js(source):
        return command(api+"/execute/sync",{"script":source,"args":[]})
    return command,api,cdp,js,version


def run():
    _stage("namespace")
    require_namespace()
    # Resolve the stock hosted binaries before the fixture scrubs PATH, as
    # Saved Reader does. There is no download, alternate binary or fallback.
    _stage("chrome_driver_lookup")
    chrome, driver = (shutil.which(name) for name in ("google-chrome","chromedriver"))
    assert chrome and driver and all(Path(name).is_absolute() for name in (chrome,driver))
    _stage("local_tls")
    with ExitStack() as stack:
        os.umask(0o077)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="cutline-native-duration-",dir="/tmp"))).resolve()
        write_marker(home/PARENT_MARKER,{**fixture_token(home,os.getpid()),"nonce":secrets.token_hex(32)})
        stack.enter_context(patch.dict(os.environ,home_env(home),clear=True))
        assert all(shutil.which(name) for name in ("openssl","certutil")), "Hosted TLS tools required."
        prepare_local_cert(home)
        _stage("fresh_worker")
        first,port = start_worker(stack,home,0,"fresh")
        before = snapshot_observed_rows(home/"studio")
        assert not any(before.values()), "Only a fresh synthetic workspace is allowed"
        origin = "https://127.0.0.1:"+str(port)
        command,api,cdp,js,version = launch_chrome(stack,home,chrome,driver)
        _stage("chrome_initial_cdp")
        cdp("Emulation.setDeviceMetricsOverride",width=390,height=844,deviceScaleFactor=1,mobile=True)
        cdp("Emulation.setEmulatedMedia",features=[{"name":"prefers-reduced-motion","value":"reduce"}])
        native_activations = []

        def ready(name):
            expression = "document.getElementById("+json.dumps("director-"+name)+")"
            _wait(lambda: js("let el="+expression+";return !!el&&!el.matches(':disabled')&&!el.closest('[hidden]');"),
                  "Director "+name+" ready",seconds=8)
        def click(name):
            ready(name)
            js("document.getElementById("+json.dumps("director-"+name)+").scrollIntoView({block:'center',behavior:'instant'})")
            _click(command,api,"#director-"+name)
            native_activations.append(name)
        def native_key_activate(name, key):
            # Tab and activate the same controls through browser-trusted input,
            # as the ordinary Director preview proof does. No script activation.
            ready(name)
            target = json.dumps("director-"+name)
            def press(value):
                command(api+"/actions",{"actions":[{"type":"key","id":"director-duration-keyboard",
                    "actions":[{"type":"keyDown","value":value},{"type":"keyUp","value":value}]}]})
            for _ in range(75):
                if js("return document.activeElement.id === "+target):
                    press(key)
                    native_activations.append(name)
                    return
                press("\ue004")
            raise AssertionError("Expected the Director control to be keyboard-reachable.")
        def contains(needle):
            return js("return document.getElementById('director-duration-actions-status').textContent.includes("+json.dumps(needle)+")")
        def exact_trace(rows):
            assert [(r.get("path"),r.get("app_status"),r.get("visible_status")) for r in trace(home)] == rows
        def proof_unchanged():
            assert snapshot_observed_rows(home/"studio") == before

        _stage("stock_page")
        command(api+"/url",{"url":origin+BOOTSTRAP})
        ready("import-save")
        assert js("return location.pathname==='/director'&&isSecureContext&&self.innerWidth===390")
        assert js("return /^([a-f0-9]{32})$/.test(document.querySelector('meta[name=director-duration-authority-epoch]').content)")
        cookies = cdp("Network.getCookies",urls=[origin+"/director"])["cookies"]
        cookie, = (item for item in cookies if item["name"]==SESSION_COOKIE)
        assert cookie["secure"] and cookie["httpOnly"] and cookie["sameSite"]=="Lax"
        assert cookie["domain"]=="127.0.0.1" and cookie["path"]=="/"
        del cookie,cookies
        _stage("preview_authority")
        assert js("return document.visibilityState==='visible' && "
                  "document.querySelector('meta[name=director-duration-actions]').content==='on'")
        ready("no-preferred-length")
        assert js("return !document.getElementById('director-no-preferred-length').checked && "
                  "document.getElementById('director-duration-proposal-check').disabled")
        _stage("preview_fixture")
        fixture = json.loads((ROOT/"tests/fixtures/v3_director/corpus.json").read_text())["cases"][0]
        draft, brief = fixture["candidate"], fixture["brief"]
        draft["manifest"]["duration_policy"]["target_frames"] = 870
        settings = {"brief":brief["brief"],"genre":brief["genre"],"audience":brief["audience"],
                    "narration":brief["narration"],"factual":brief["factual_mode"],
                    "maximum":str(brief["duration_policy"]["maximum_frames"]//30),
                    "minimum-mode":"off" if brief["duration_policy"]["minimum_frames"] is None else "on",
                    "minimum":("" if brief["duration_policy"]["minimum_frames"] is None else
                               str(brief["duration_policy"]["minimum_frames"]//30)),
                    "quote-cap":"","sources":json.dumps(brief["sources"]),
                    "modes":json.dumps(brief["required_video_modes"]),"response":json.dumps(draft)}
        _stage("preview_fields")
        assert js("const inputs=Object.entries("+json.dumps(settings)+"); for (const [key,val] of inputs) {"
                  "const e=document.getElementById('director-'+key);e.value=val;e.dispatchEvent(new Event('change',{bubbles:true}));}"
                  "return inputs.every(([key,val])=>document.getElementById('director-'+key).value===val)")
        _stage("preview_toggle_keyboard")
        native_key_activate("no-preferred-length","\ue00d")
        _stage("preview_toggle_checked")
        assert js("return document.getElementById('director-no-preferred-length').checked && "
                  "document.getElementById('director-import-save').disabled")
        _stage("preview_command_keyboard")
        native_key_activate("duration-proposal-check","\ue007")
        _stage("preview_result")
        def preview_result():
            state = js("const s=document.getElementById('director-duration-proposal-status').textContent;"
                       "return !s||s==='Checking the supplied plan…' ? 0 : "
                       "s.endsWith('Nothing was sent.') ? 1 : 2")
            if state == 1:
                _stage("preview_fields_rejected")
                raise AssertionError("The native form rejected the synthetic preview before dispatch.")
            return state == 2
        _wait(preview_result,"genuine optional duration preview",seconds=8)
        exact_trace([(ACTION["PREVIEW"],200,200)])
        _stage("preview_text")
        assert js("return document.getElementById('director-duration-proposal-status').textContent.includes('29.00 s (870 frames)')"
                  "&& document.getElementById('director-duration-proposal-status').textContent.includes('30.00 s (900 frames)')")
        _stage("preview_freeze_ready")
        ready("duration-freeze")
        _stage("freeze_dispatch")
        click("duration-freeze")
        ready("duration-retry")
        exact_trace([(ACTION["PREVIEW"],200,200),(ACTION["FREEZE"],None,None)])
        assert contains("Nothing will retry automatically.")
        proof_unchanged()
        _stage("exact_freeze_retry")
        click("duration-retry")
        ready("duration-adopt")
        retry_rows = trace(home)
        assert retry_rows[1]["transport_closed"] is True
        assert retry_rows[1]["body_sha256"] == retry_rows[2]["body_sha256"]
        assert retry_rows[1]["command_sha256"] == retry_rows[2]["command_sha256"]
        committed_trace = [(ACTION["PREVIEW"],200,200),(ACTION["FREEZE"],None,None),
                           (ACTION["FREEZE"],201,201),(ACTION["ADOPT"],201,None)]
        _stage("adoption_disconnect")
        click("duration-adopt")
        ready("duration-retry")
        exact_trace(committed_trace)
        assert trace(home)[-1]["transport_closed"] is True
        assert contains("The saved result wasn’t verified.")
        assert not contains("Saved duration:")
        proof_unchanged()
        doc,digest = stored_adoption(home/"studio")
        assert (doc["adopted_preferred_frames"],doc["binding"]["planned_frames"],
                doc["binding"]["original_intent"]["preferred_frames"]) == (870,900,None)
        assert doc["import_started"] is False and doc["provider_dispatch_authorized"] is False

        _stage("reopen_worker")
        stop(first)
        assert first.returncode is not None
        second, same = start_worker(stack,home,port,"reopened")
        assert same == port and second.pid != first.pid
        _stage("receipt_after_reload")
        command(api+"/refresh",{},method="POST")  # Real reload of the same browser tab and HTTPS origin.
        ready("duration-receipt")
        assert js("return document.getElementById('director-duration-retry').hidden"
                  "&& document.getElementById('director-duration-retry').disabled")
        exact_trace(committed_trace)  # Reconnect did not resend anything.
        owned_reads = stock_browser_reads(home)
        assert owned_reads and owned_reads[0] == {"phase":"first","owned_stock_jobs":200}
        assert owned_reads[-1] == {"phase":"restarted","owned_stock_jobs":200}
        click("duration-receipt")
        _wait(lambda: contains("Previous saved duration: 29.00 s (870 frames). Planned timeline: 30.00 s (900 frames)."),
              "exact historical receipt after process restart",seconds=8)
        exact_trace(committed_trace+[(ACTION["RECEIPT"],200,200)])
        last = trace(home)[-1]
        assert last["phase"] == "restarted" and last["receipt_sha256"] == digest and last["replayed"] is True
        assert stored_adoption(home/"studio") == (doc,digest)
        proof_unchanged()
        assert native_activations == ["no-preferred-length","duration-proposal-check","duration-freeze",
                                      "duration-retry","duration-adopt","duration-receipt"]
        _stage("network_observer")
        posts = []
        network_failures = set()
        for item in command(api+"/se/log",{"type":"performance"}):
            event = json.loads(item["message"])["message"]
            params = event.get("params",{})
            if event["method"] == "Network.requestWillBeSent":
                req = params["request"]
                url = urlsplit(req["url"])
                if url.scheme not in {"http","https"}:
                    continue
                assert f"{url.scheme}://{url.netloc}" == origin, "Chrome attempted an external request"
                if req["method"] not in ("GET","HEAD"):
                    assert req["method"] == "POST"
                    posts.append((url.path,params["requestId"]))
            elif event["method"] == "Network.loadingFailed" and params.get("errorText") in {
                    "net::ERR_EMPTY_RESPONSE","net::ERR_CONNECTION_CLOSED","net::ERR_CONNECTION_RESET"}:
                network_failures.add(params["requestId"])
        assert [path for path,_ in posts] == [PREVIEW,freeze.PATH,freeze.PATH,adopt.PATH,adopt.READ_PATH]
        assert len({request_id for _, request_id in posts}) == len(posts)
        assert {req for _,req in posts} & network_failures == {posts[1][1],posts[3][1]}
        print(json.dumps({"qualification":"private_native_duration_restart_v1","browser":version,
            "css_viewport":390,"native_same_page_freeze_retry":True, "adoption_201_withheld":True,
            "fresh_process_same_https_origin":True,"receipt_sha256":digest,"committed_freeze_rows":1,
            "browser_post_requests":len(posts),"native_command_activations":len(native_activations)-1,
            "browser_connection_losses_before_http_response":2,"automatic_duplicate_requests":0,
            "canonical_adoption_rows":1,"native_adoption_binding_rows":1,"adopted_frames":870,
            "planned_frames":900,"original_preference_frames":None,
            "observed_studio_execution_and_ledger_rows_unchanged":True,
            "observed_execution_and_ledger_tables":len(TRACKED)}),flush=True)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 5 and sys.argv[1] == "--worker" and sys.argv[4] in ("fresh","reopened"):
            worker(Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4]=="fresh")
        elif len(sys.argv) == 1:
            run()
        else:
            raise SystemExit("Use the hosted isolated runner command with no arguments.")
    except Exception:
        _diagnose()
        raise SystemExit(1) from None

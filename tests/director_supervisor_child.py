"""Single-purpose child of test_v3_director_supervisor; never a live entrypoint."""
import os
from pathlib import Path
import sys
import time


def require(ok):
    if not ok:
        os._exit(80)


def audit(event, args):
    if event.startswith("socket.") or event in {
            "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.fork", "os.forkpty"}:
        os._exit(81)


def exercise():
    sys.addaudithook(audit)
    probe = sys.argv[1:] == ["--check-fence"]
    require(sys.flags.isolated and sys.flags.no_site and (len(sys.argv) == 1 or probe))
    require(os.getsid(0) == os.getpid() and os.getpgrp() == os.getpid())
    require(set(os.environ) <= {"LC_CTYPE"})
    root = Path.cwd()
    require(root.name.startswith("tmp") and root.stat().st_mode & 0o077 == 0)
    require((root / "FIXTURE_ONLY").read_bytes() == b"Director disposable child v1")
    scenario = (root / "launch").read_text("ascii")
    require(scenario in {"presession", "startup", "dns", "read", "redirect", "status", "receipt",
                         "before_custody", "after_custody", "wrong_binding",
                         "revoked", "completed", "lost_ack"})
    if scenario == "startup" and not probe:
        Path("boot").touch(exist_ok=False)
        time.sleep(120)
    import sysconfig
    here = Path(__file__).resolve().parent
    sys.path[:0] = [str(here.parent), str(here), sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]

    import http.client
    import io
    import json
    import secrets
    import socket
    import ssl
    import stat
    import urllib.request
    from email.message import Message
    from hashlib import sha256
    from unittest.mock import patch

    from cutline.db import Conflict, Store
    from cutline.workspaces import Workspaces
    from cutline.v3.costing import CATEGORIES, DIRECTOR_NAMESPACE, Charge, Quote, Tariff
    from cutline.v3.director import ModelRequest
    from cutline.v3.director_attempt import DirectorApproval, DirectorAttempt, RetainedReceipt
    from cutline.v3.director_journal import DirectorJournal
    from cutline.v3.execution import canonical, TrustedScope
    from cutline.v3.provider_adapters import INTERACTIONS, TransportRequest
    from cutline.v3.provider_http import (ControlledHTTPTransport, HTTPTransportError, PinnedCredential,
                                          request_fingerprint, secure_opener)
    from cutline.v3.store import V3Store
    from tools import v3_prism_projection as prism
    from tools.v3_prism_signed_fixture import assess_signed_fixture
    from test_v3_prism_signed_fixture import envelope, wire

    scope = TrustedScope("owner", "default")
    store = Store(root / "workspace", require_existing=True)
    Workspaces(store)
    journal = DirectorJournal(V3Store(store, scope))
    with store.tx(False) as cx:
        (row,) = cx.execute("SELECT run_id, quote_json FROM v3_spend_reservations")
        run_id, created = row["run_id"], json.loads(row["quote_json"])["created_at"]
    job = run_id.removeprefix(DIRECTOR_NAMESPACE)
    saved = journal.view(job, include_evidence=True)["attempts"][0]
    raw = prism.body_bytes(ModelRequest(**saved["intent"]["request"]))
    request = TransportRequest("POST", INTERACTIONS, prism.HEADERS, raw.decode(), "version-test",
                               "project-test", 10, 524288)
    tariff = Tariff("fiction", "v1", "planning_text", 210000, evidence_ref="test:fiction")
    quote = Quote("owner/default", run_id, saved["intent_sha256"], request_fingerprint(request, scope),
                  "fixture", (Charge("text", "planning", tariff, 1, 1, 1),),
                  tuple((c, "Not in fixture") for c in sorted(CATEGORIES - {"planning"})), created, created+300)
    approved = DirectorApproval("a"*40, "b"*40, "c"*64, "d"*64, 21, quote)
    control = wire(envelope(canonical(prism.prism()[1])))

    def packet(body, approval):
        # Fixed synthetic HTTPS-200 evidence only. No request, resolver data
        # or credential here. Compare exact canonical bytes on recovery.
        binding = {"version": "synthetic-v1", "scope": scope.to_dict(), "attempt": auth.attempt_id,
                   "approval": approval, "request_digest": quote.request_digest, "status": 200,
                   "response_sha256": sha256(body).hexdigest()}
        return canonical(binding).encode() + b"\n" + body

    custody = Path("private-effect")

    def attest():
        expected = packet(control, approved.fingerprint)
        try:
            fd = os.open(custody, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as f:
            entry = os.fstat(fd)
            if (not stat.S_ISREG(entry.st_mode) or stat.S_IMODE(entry.st_mode) != 0o600
                    or entry.st_uid != os.geteuid() or entry.st_nlink != 1
                    or f.read(len(expected) + 1) != expected):
                return None
        return RetainedReceipt(auth.attempt_id, quote.request_digest, approved.fingerprint,
                               sha256(control).hexdigest())

    if probe:
        # A new interpreter has no live lease, pin, opener or in-memory body.
        # Inspect an interrupted attempt before trying the original approval.
        require(not Path("lease").exists())
        auth = DirectorAttempt(journal, job, request, approved, current_approval=lambda cx: None,
                               retained_receipt=attest)
        if auth.ledger.inspect(auth.attempt_id)["state"] == "dispatching":
            auth.record()
        restarted = DirectorAttempt(journal, job, request, approved, current_approval=lambda cx: approved)
        try:
            restarted._issue(scope, quote.request_digest, "create")
        except Conflict:
            return 0
        return 83
    lease = Path("lease").read_text("ascii")
    parent, child, deadline = map(int, lease.split())
    require(parent > 1 and child == os.getpid() and parent == os.getppid())

    def current(cx):
        require(cx.in_transaction)
        if (os.getppid() == parent and time.monotonic_ns() < deadline
                and Path("lease").read_text("ascii") == lease):
            return approved
        return None

    # Never import a credential or serialize even the fake pin.
    secret = secrets.token_urlsafe(32)

    def resolve(bound_scope, version, project):
        require((bound_scope, version, project) == (scope, "version-test", "project-test"))
        return PinnedCredential(scope, version, project, secret)

    def retain(body):
        # Publish the fully synced private record without replacing an earlier
        # record. A crash leaving only the staging file cannot prove acceptance.
        temp = Path("private-effect.pending")
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(packet(body, "0"*64 if scenario == "wrong_binding" else approved.fingerprint))
            f.flush()
            os.fsync(fd)
        os.link(temp, custody)
        temp.unlink()
        directory = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    auth = DirectorAttempt(journal, job, request, approved, current_approval=current, retained_receipt=attest)

    class Reply(io.BytesIO):
        def __init__(self):
            data = b'{"status":"completed"}' if scenario == "receipt" else control
            super().__init__(data)
            self.code = self.status = {"redirect": 302, "status": 99}.get(scenario, 200)
            self.reason = "Offline"
            self.headers = Message()
            self.headers["Content-Type"] = "application/json"
            self.headers["Content-Length"] = str(len(data))
            if scenario == "redirect":
                self.headers["Location"] = "https://elsewhere.invalid/again"

        def info(self):
            return self.headers

        def geturl(self):
            return self.url

        def read1(self, size):
            if scenario == "read":
                Path("reading").touch(exist_ok=False)
                time.sleep(120)
            return super().read1(size)

    def blocked_dns(*args, **kwargs):
        require(scenario == "dns")
        Path("resolving").touch(exist_ok=False)
        time.sleep(120)

    class LocalHTTPS:
        debuglevel = 0
        sock = None

        def __init__(self, host, *, timeout, context, **kwargs):
            with open("connections", "ab") as f:
                f.write(b"1")
            require(host == "generativelanguage.googleapis.com" and 0 < timeout <= 10)
            require(context.minimum_version >= ssl.TLSVersion.TLSv1_2 and context.check_hostname
                    and context.verify_mode == ssl.CERT_REQUIRED and context.keylog_filename is None)

        def set_debuglevel(self, level):
            require(level == 0)

        def request(self, method, route, body, headers, **kwargs):
            require((method, route, body) == ("POST", "/v1beta/interactions", raw))
            require(headers.get("X-Goog-Api-Key") == secret and "Proxy-Authorization" not in headers)
            if scenario == "dns":
                socket.getaddrinfo("generativelanguage.googleapis.com", 443)

        def getresponse(self):
            return Reply()

        def close(self):
            pass

    with (patch.object(http.client, "HTTPSConnection", LocalHTTPS),
          patch.object(socket, "getaddrinfo", blocked_dns),
          patch("cutline.provider_settings._decrypt", side_effect=AssertionError("No secrets")),
          patch.object(urllib.request, "getproxies", return_value={"https": "https://forbidden.invalid"})):
        configured = secure_opener()
        require(not any(isinstance(h, urllib.request.ProxyHandler) and h.proxies for h in configured.handlers))
        transport = ControlledHTTPTransport(enabled=True, scope=scope, credential_resolver=resolve, opener=configured)
        if scenario == "revoked":
            claim = auth._claim
            def revoke(permit):
                claimed = claim(permit)
                Path("lease").write_text("revoked", encoding="ascii")
                return claimed
            auth._claim = revoke
        try:
            response = auth.exchange(request, transport=transport)
        except HTTPTransportError as exc:
            require(exc.code == {"revoked": "PERMIT_CLAIM_REFUSED", "status": "INVALID_HTTP_STATUS",
                                 "redirect": "REDIRECT_DENIED"}.get(scenario))
            require(exc.may_have_been_sent == (scenario != "revoked"))
            return 10
        require(response.status == 200 and response.final_url == INTERACTIONS)
        if scenario == "before_custody":
            Path("received").touch(exist_ok=False)
            time.sleep(120)
        retain(response.body)
        if scenario in {"after_custody", "wrong_binding"}:
            Path("stored").touch(exist_ok=False)
            time.sleep(120)
        state = auth.record()["state"]
        if scenario == "receipt":
            require(state == "uncertain")
            return 10
        require(state == "accepted" and scenario in {"completed", "lost_ack"})
        if scenario == "lost_ack":
            Path("accepted").touch(exist_ok=False)
            time.sleep(120)
        review = assess_signed_fixture(response.body)
        require(review["outcome"] == "valid_draft" and "SOURCE_REVIEW_REQUIRED" in review["review"]
                and review["dispatch_authorized"] is False and review["provider_requests"] == 0
                and review["invoice_ceiling"] is None)
        return 0


if __name__ == "__main__":
    os._exit(exercise())

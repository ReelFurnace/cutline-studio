"""Every HTTP response is injected. No socket, account or paid provider calls."""
from dataclasses import replace
from email.message import Message
import io
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from cutline.v3.execution import TrustedScope
from cutline.v3.provider_adapters import API_REVISION, INTERACTIONS, ORIGIN, TransportRequest
from cutline.v3.provider_http import (
    CHUNK_BYTES, ControlledHTTPTransport, HTTPTransportError, NetworkPermit,
    PinnedCredential, request_fingerprint, secure_opener, validate_request,
)

SCOPE = TrustedScope("owner", "default")
SECRET = "fixture_key_that_never_leaves_process"
FILE = ORIGIN + "/v1beta/files/fixture-video"


def request(operation="create", **changes):
    method, url, body = {
        "create": ("POST", INTERACTIONS, '{"model":"gemini-omni-1.2-flash","input":"fixture"}'),
        "poll": ("GET", INTERACTIONS+"/job-original", None),
        "cancel": ("POST", INTERACTIONS+"/job-original/cancel", "{}"),
        "file": ("GET", FILE, None),
        "download": ("GET", FILE+":download?alt=media", None),
    }[operation]
    values = dict(method=method, url=url,
        headers=(("Api-Revision", API_REVISION), ("Content-Type", "application/json"),
                 ("Accept", "video/mp4" if operation == "download" else "application/json")),
        body_json=body, credential_version="original-key-version", provider_account_id="original-project",
        timeout_seconds=10, maximum_bytes=1048576, allow_redirects=False)
    values.update(changes)
    return TransportRequest(**values)


class Clock:
    def __init__(self):
        self.wall, self.tick = 1000.0, 10.0

    def time(self):
        return self.wall

    def monotonic(self):
        return self.tick


class Response:
    def __init__(self, body=b'{"id":"job-original"}', *, status=200, url=INTERACTIONS,
                 headers=None, after_read=None, read_error=None):
        self.status, self.url = status, url
        self.headers = Message()
        for key, value in headers if headers is not None else (("Content-Type", "application/json"), ("Content-Length", str(len(body)))):
            self.headers[key] = value
        self.body = io.BytesIO(body)
        self.read_sizes, self.closed = [], False
        self.after_read, self.read_error = after_read, read_error

    def geturl(self):
        return self.url

    def read1(self, maximum):
        self.read_sizes.append(maximum)
        if self.read_error is not None:
            raise self.read_error
        value = self.body.read1(maximum)
        if self.after_read:
            self.after_read()
        return value

    def close(self):
        self.closed = True
        self.body.close()


class Opener:
    def __init__(self, response):
        self.response, self.calls = response, []

    def open(self, req, *, timeout):
        self.calls.append((req, timeout))
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.directory.chmod(0o700)
        self.claimed, self.resolved, self.issued = [], [], []

    def permit(self, scope, digest, operation):
        self.issued.append((scope, digest, operation))
        return NetworkPermit("permit-1", scope, digest, operation,
            "original-key-version", "original-project", 990, 1100)

    def claim(self, permit):
        self.claimed.append(permit.permit_id)
        return len(self.claimed) == 1

    def credential(self, scope, version, account):
        self.resolved.append((scope, version, account))
        return PinnedCredential(scope, version, account, SECRET)

    def transport(self, response=None, **changes):
        self.opener = Opener(response or Response())
        values = dict(enabled=True, scope=SCOPE, permit_issuer=self.permit,
            claim_permit=self.claim, credential_resolver=self.credential, opener=self.opener,
            spool_directory=self.directory, clock=self.clock.time, monotonic=self.clock.monotonic)
        values.update(changes)
        return ControlledHTTPTransport(**values)

    def rejected(self, transport, req=None, *, code=None, sent=False):
        with self.assertRaises(HTTPTransportError) as caught:
            transport.request(req or request())
        self.assertEqual(caught.exception.may_have_been_sent, sent)
        if code is not None:
            self.assertEqual(caught.exception.code, code)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertNotIn(SECRET, repr(caught.exception.public()))
        self.assertFalse(caught.exception.public()["releases_reservation"])
        return caught.exception

    def test_default_disabled_performs_no_lookup_claim_or_io(self):
        transport = self.transport(enabled=False)
        self.rejected(transport, code="NETWORK_DISABLED")
        self.assertEqual((self.issued, self.resolved, self.claimed, self.opener.calls), ([], [], [], []))
        self.assertFalse(transport.offline_fixture)
        self.assertFalse(transport.qualifications()["production_qualified"])
        self.assertFalse(transport.qualifications()["strict_wall_time_qualified"])

    def test_enabled_flag_without_all_trusted_authorities_cannot_dispatch(self):
        for missing in ("scope", "permit_issuer", "claim_permit", "credential_resolver"):
            with self.subTest(missing=missing):
                transport = self.transport(**{missing: None})
                self.rejected(transport, code="DISPATCH_AUTHORITY_REQUIRED")
                self.assertEqual(self.opener.calls, [])

    def test_exact_request_permit_pins_scope_method_body_and_limits(self):
        original = request_fingerprint(request(), SCOPE)
        for changed in (request("poll"), request(body_json='{"input":"changed"}'), request(timeout_seconds=9),
                        request(maximum_bytes=1234), request(credential_version="new-key")):
            self.assertNotEqual(original, request_fingerprint(changed, SCOPE))
        self.assertNotEqual(original, request_fingerprint(request(), TrustedScope("owner", "other")))
        transport = self.transport()
        result = transport.request(request())
        self.assertEqual(result.status, 200)
        self.assertEqual(self.claimed, ["permit-1"])
        self.assertEqual(len(self.opener.calls), 1)
        wire, timeout = self.opener.calls[0]
        self.assertEqual(wire.get_method(), "POST")
        self.assertEqual(wire.get_header("X-goog-api-key"), SECRET)
        self.assertEqual(wire.get_header("Api-revision"), API_REVISION)
        self.assertEqual(wire.get_header("Accept-encoding"), "identity")
        self.assertEqual(timeout, 10)
        self.assertNotIn(SECRET, repr(result))

    def test_permit_replay_refused_before_second_secret_lookup_or_io(self):
        transport = self.transport()
        transport.request(request())
        self.rejected(transport, code="PERMIT_ALREADY_USED")
        self.assertEqual(len(self.opener.calls), 1)
        self.assertEqual(len(self.resolved), 1)

    def test_atomic_claim_refusal_does_not_reach_network(self):
        transport = self.transport(claim_permit=lambda permit: False)
        self.rejected(transport, code="PERMIT_CLAIM_REFUSED")
        self.assertEqual(self.opener.calls, [])
        self.rejected(transport, code="PERMIT_ALREADY_USED")

    def test_permit_claim_error_is_safe_and_not_a_dispatch(self):
        def fail(_permit):
            raise RuntimeError(SECRET)
        transport = self.transport(claim_permit=fail)
        self.rejected(transport, code="PERMIT_CLAIM_UNAVAILABLE")
        self.assertEqual(self.opener.calls, [])

    def test_expired_foreign_or_changed_request_permits_are_refused(self):
        baseline = self.permit(SCOPE, request_fingerprint(request(), SCOPE), "create")
        for changed in (replace(baseline, expires_at=999), replace(baseline, request_digest="0"*64),
                        replace(baseline, scope=TrustedScope("foreign", "default")),
                        replace(baseline, credential_version="changed-key"), replace(baseline, provider_account_id="changed-project"),
                        replace(baseline, operation="cancel")):
            with self.subTest(changed=changed):
                transport = self.transport(permit_issuer=lambda *_: changed)
                self.rejected(transport, code="PERMIT_MISMATCH_OR_EXPIRED")
                self.assertEqual(self.opener.calls, [])

    def test_permit_expiring_during_credential_lookup_never_dispatches(self):
        def delayed(*args):
            self.clock.wall = 1101
            return self.credential(*args)
        transport = self.transport(credential_resolver=delayed)
        self.rejected(transport, code="PERMIT_MISMATCH_OR_EXPIRED")
        self.assertEqual(self.opener.calls, [])

    def test_missing_original_credential_and_foreign_account_do_not_fallback(self):
        for resolver in (lambda *_: None, lambda *_: PinnedCredential(SCOPE, "changed", "original-project", SECRET),
                         lambda *_: PinnedCredential(TrustedScope("foreign", "default"), "original-key-version", "original-project", SECRET),
                         lambda *_: PinnedCredential(SCOPE, "original-key-version", "changed-project", SECRET)):
            transport = self.transport(credential_resolver=resolver)
            self.rejected(transport, code="CREDENTIAL_PIN_MISMATCH")
            self.assertEqual(self.opener.calls, [])

    def test_credential_exception_redacted_and_secret_repr_is_hidden(self):
        def fail(*_):
            raise RuntimeError(SECRET)
        transport = self.transport(credential_resolver=fail)
        self.rejected(transport, code="ORIGINAL_CREDENTIAL_UNAVAILABLE")
        self.assertNotIn(SECRET, repr(PinnedCredential(SCOPE, "original-key-version", "original-project", SECRET)))
        self.assertEqual(HTTPTransportError(SECRET).public()["code"], "TRANSPORT_CONTRACT_ERROR")

    def test_allowlist_rejects_user_host_path_credentials_and_query_injection(self):
        invalid = ("https://evil.invalid/v1beta/interactions", "http://generativelanguage.googleapis.com/v1beta/interactions",
            INTERACTIONS+"?key="+SECRET, "https://generativelanguage.googleapis.com@evil.invalid/v1beta/interactions",
            INTERACTIONS+"/../files/private", INTERACTIONS+"/receipt%2Fother", FILE+":download?alt=media&key="+SECRET,
            FILE+"#fragment", "file:///tmp/private")
        for url in invalid:
            transport = self.transport()
            self.rejected(transport, request(url=url), code="ENDPOINT_DENIED")
            self.assertEqual(self.opener.calls, [])

    def test_request_header_injection_revision_drift_and_redirect_flag_fail(self):
        for changed in (request(headers=request().headers + (("Authorization", SECRET),)),
            request(headers=(("Api-Revision", "old"), *request().headers[1:])), request(allow_redirects=True),
            request(headers=(("Api-Revision", API_REVISION), ("api-revision", API_REVISION), ("Accept", "application/json")))):
            transport = self.transport()
            self.rejected(transport, changed)
            self.assertEqual(self.opener.calls, [])

    def test_body_and_resource_limits_fail_before_lookup(self):
        cases = (request(timeout_seconds=True), request(timeout_seconds=61), request(maximum_bytes=0),
                 request(maximum_bytes=100*1024*1024), request(body_json='{"a":1,"a":2}'),
                 request(body_json='{"x":NaN}'), request(body_json='{"x":"\\ud800"}'),
                 request(body_json='{"\\ud800":1}'), request(body_json='['+'0'*65536+']'),
                 request("poll", body_json="{}"), request("cancel", body_json='{"new":"purchase"}'))
        for changed in cases:
            transport = self.transport()
            self.rejected(transport, changed)
            self.assertEqual(self.opener.calls, [])

    def test_all_allowed_operations_use_exact_methods_and_no_extra_request(self):
        for operation in ("poll", "file", "cancel"):
            self.claimed.clear()
            req = request(operation)
            response = Response(url=req.url)
            transport = self.transport(response)
            self.assertEqual(transport.request(req).status, 200)
            self.assertEqual(len(self.opener.calls), 1)
            self.assertEqual(self.opener.calls[0][0].get_method(), req.method)
            self.assertTrue(response.closed)

    def test_open_timeout_is_uncertain_and_never_retried(self):
        transport = self.transport(TimeoutError(SECRET))
        self.rejected(transport, code="HTTP_OUTCOME_UNKNOWN", sent=True)
        self.assertEqual(len(self.opener.calls), 1)
        self.rejected(transport, code="PERMIT_ALREADY_USED")

    def test_opener_cannot_reclassify_a_started_attempt_as_definitely_unsent(self):
        transport = self.transport(HTTPTransportError("LOCAL_TRANSPORT_REFUSAL"))
        self.rejected(transport, code="LOCAL_TRANSPORT_REFUSAL", sent=True)
        self.assertEqual(len(self.opener.calls), 1)

    def test_invalid_permit_lifetime_and_malformed_status_are_rejected(self):
        baseline = self.permit(SCOPE, request_fingerprint(request(), SCOPE), "create")
        for changes in ({"issued_at": True}, {"expires_at": 2000}, {"expires_at": 990}):
            with self.subTest(changes=changes), self.assertRaises(HTTPTransportError):
                replace(baseline, **changes)
        response = Response(status=True)
        self.rejected(self.transport(response), code="INVALID_HTTP_STATUS", sent=True)
        self.assertTrue(response.closed)

    def test_http_rejection_preserves_status_without_claiming_no_charge(self):
        headers = Message()
        headers["Content-Type"] = "application/json"
        body = b'{"error":"fixture quota"}'
        headers["Content-Length"] = str(len(body))
        rejected = HTTPError(INTERACTIONS, 429, "fixture", headers, io.BytesIO(body))
        transport = self.transport(rejected)
        result = transport.request(request())
        self.assertEqual(result.status, 429)
        self.assertEqual(result.body, body)
        self.assertEqual(len(self.opener.calls), 1)

    def test_redirect_status_or_changed_final_location_is_rejected(self):
        for response in (Response(status=302), Response(url="https://evil.invalid/result")):
            self.claimed.clear()
            transport = self.transport(response)
            self.rejected(transport, code="REDIRECT_DENIED", sent=True)
            self.assertEqual(len(self.opener.calls), 1)
            self.assertEqual(response.read_sizes, [])
            self.assertTrue(response.closed)

    def test_bodies_are_read_in_bounded_chunks_and_response_is_closed(self):
        body = b"x"*(CHUNK_BYTES*2+7)
        response = Response(body)
        transport = self.transport(response)
        result = transport.request(request())
        self.assertEqual(result.body, body)
        self.assertLessEqual(max(response.read_sizes), CHUNK_BYTES)
        self.assertGreaterEqual(len(response.read_sizes), 4)
        self.assertTrue(response.closed)

    def test_declared_oversize_is_refused_without_reading_body(self):
        response = Response(headers=(("Content-Type", "application/json"), ("Content-Length", "1001")))
        transport = self.transport(response)
        self.rejected(transport, request(maximum_bytes=1000), code="RESPONSE_TOO_LARGE", sent=True)
        self.assertEqual(response.read_sizes, [])

    def test_undeclared_oversize_stops_at_limit_plus_one(self):
        response = Response(b"x"*2001, headers=(("Content-Type", "application/json"),))
        transport = self.transport(response)
        self.rejected(transport, request(maximum_bytes=1000), code="RESPONSE_TOO_LARGE", sent=True)
        self.assertEqual(response.read_sizes, [1001])
        self.assertTrue(response.closed)

    def test_partial_response_and_read_failure_are_uncertain(self):
        partial = Response(b"x", headers=(("Content-Type", "application/json"), ("Content-Length", "100")))
        transport = self.transport(partial)
        self.rejected(transport, code="PARTIAL_RESPONSE", sent=True)
        self.claimed.clear()
        failure = Response(read_error=OSError(SECRET))
        transport = self.transport(failure)
        self.rejected(transport, code="HTTP_OUTCOME_UNKNOWN", sent=True)
        self.assertTrue(failure.closed)

    def test_slow_chunks_trigger_checked_deadline_and_close_response(self):
        def advance():
            self.clock.tick += 6
        response = Response(b"x"*(CHUNK_BYTES+10), after_read=advance)
        transport = self.transport(response)
        self.rejected(transport, code="TRANSPORT_DEADLINE", sent=True)
        self.assertEqual(len(response.read_sizes), 2)
        self.assertTrue(response.closed)
        self.assertEqual(len(self.opener.calls), 1)

    def test_local_deadline_before_open_is_definitely_not_sent(self):
        def claim(permit):
            self.clock.tick += 11
            return True
        transport = self.transport(claim_permit=claim)
        self.rejected(transport, code="TRANSPORT_DEADLINE")
        self.assertEqual(self.opener.calls, [])

    def test_compressed_ambiguous_or_injected_headers_fail_closed(self):
        cases = (("Content-Encoding", "gzip"), ("Content-Length", "12\r\nInjected: yes"),
                 ("Transfer-Encoding", "gzip"))
        for pair in cases:
            self.claimed.clear()
            response = Response(headers=(("Content-Type", "application/json"), pair))
            transport = self.transport(response)
            self.rejected(transport, code="RESPONSE_HEADERS", sent=True)
            self.assertEqual(response.read_sizes, [])
        for pairs in ((("Content-Length", "12"), ("Content-Length", "12")),
                      (("Content-Length", "12"), ("Transfer-Encoding", "chunked"))):
            self.claimed.clear()
            transport = self.transport(Response(headers=(("Content-Type", "application/json"), *pairs)))
            self.rejected(transport, code="RESPONSE_HEADERS", sent=True)

    def test_repeated_vary_is_ignored_but_every_line_has_original_limits(self):
        fixed = (("Content-Type", "application/json"), ("Content-Length", "2"))
        lines = (("Vary", "Origin"), ("vary", "X-Origin"), ("Vary", "Referer"))
        result = self.transport(Response(b"{}", headers=fixed + lines)).request(request())
        self.assertEqual(result.body, b"{}")
        self.assertEqual(result.headers, fixed)  # No cache metadata surfaced.
        for excess in ((("Vary", "a" * 2049),), (("Vary", "a\x01b"),),
                       (("Vary", "Origin"),) * 31):
            with self.subTest(count=len(excess)):
                self.claimed.clear()
                response = Response(b"{}", headers=fixed + lines + excess)
                self.rejected(self.transport(response), code="RESPONSE_HEADERS", sent=True)
                self.assertEqual(response.read_sizes, [])
        for extra in (("Content-Type", "application/json"), ("Content-Length", "2"),
                      ("Content-Encoding", "identity"), ("Retry-After", "2"),
                      ("Transfer-Encoding", "chunked"), ("X-Other", "fixture")):
            with self.subTest(duplicate=extra[0]):
                self.claimed.clear()
                self.rejected(self.transport(Response(b"{}", headers=fixed + lines + (extra, extra))),
                              code="RESPONSE_HEADERS", sent=True)

    def test_server_secret_echo_and_cookies_are_not_forwarded_in_headers(self):
        response = Response(headers=(("Content-Type", "application/json"), ("Set-Cookie", SECRET),
                                     ("X-Debug-Secret", SECRET), ("Retry-After", "12")))
        result = self.transport(response).request(request())
        self.assertNotIn(SECRET, repr(result))
        self.assertEqual(dict(result.headers)["Retry-After"], "12")

    def test_media_download_streams_to_private_spool_and_cleans_it(self):
        req = request("download")
        response = Response(b"media fixture"*10000, url=req.url,
                            headers=(("Content-Type", "video/mp4"),))
        result = self.transport(response).request(req)
        self.assertEqual(result.body, b"media fixture"*10000)
        self.assertLessEqual(max(response.read_sizes), CHUNK_BYTES)
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertTrue(response.closed)

    def test_missing_public_or_symlink_spool_is_refused_before_network(self):
        for directory in (None, Path("relative")):
            transport = self.transport(spool_directory=directory)
            self.rejected(transport, request("download"), code="PRIVATE_SPOOL_REQUIRED")
            self.assertEqual(self.opener.calls, [])
        self.directory.chmod(0o755)
        transport = self.transport()
        self.rejected(transport, request("download"), code="PRIVATE_SPOOL_REQUIRED")
        self.assertEqual(self.opener.calls, [])

    def test_spool_allocation_error_is_safe_and_no_dispatch(self):
        transport = self.transport()
        with patch("cutline.v3.provider_http.tempfile.TemporaryFile", side_effect=OSError(SECRET)):
            self.rejected(transport, request("download"), code="SPOOL_UNAVAILABLE")
        self.assertEqual(self.opener.calls, [])

    def test_secure_opener_disables_proxy_redirect_and_tls_key_logging(self):
        with patch("cutline.v3.provider_http.urlrequest.build_opener") as build:
            secure_opener()
        handlers = build.call_args.args
        proxy = next(x for x in handlers if type(x).__name__ == "ProxyHandler")
        self.assertEqual(proxy.proxies, {})
        redirect = next(x for x in handlers if type(x).__name__ == "_NoRedirects")
        self.assertIsNone(redirect.redirect_request(None, None, 302, "fixture", {}, "https://evil.invalid/"))
        context = next(x for x in handlers if type(x).__name__ == "HTTPSHandler")._context
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertIsNone(context.keylog_filename)


if __name__ == "__main__":
    unittest.main()

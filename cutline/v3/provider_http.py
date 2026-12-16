"""Disabled-by-default HTTPS transport library; no route or worker registration.

A trusted caller must supply exact expiring permits, an atomic single-use claim,
original credential/account bindings and an explicit enable flag. The existing
OmniAdapter intentionally rejects this non-fixture transport. Network execution
is not qualified: socket timeouts and checked deadlines do not kill blocked DNS
or prove a strict wall-time envelope. That integration gate remains explicit.
"""
from dataclasses import dataclass, field
import hashlib
from itertools import islice
import json
import math
from pathlib import Path
import re
import ssl
import stat
import tempfile
import threading
import time
from typing import Callable
from urllib import error as urlerror
from urllib import request as urlrequest

from .execution import TrustedScope, canonical
from .media_probe import disk_preflight
from .provider_adapters import API_REVISION, INTERACTIONS, ORIGIN, TransportRequest, TransportResponse

CHUNK_BYTES = 65536
MAX_REQUEST_BYTES = 65536
MAX_JSON_BYTES = 90 * 1024 * 1024
MAX_MEDIA_BYTES = 64 * 1024 * 1024
MAX_PERMITS = 4096
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_RECEIPT = r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}"
_FILE = r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?"
_ROUTES = (
    ("POST", re.compile(re.escape(INTERACTIONS) + r"\Z"), "create"),
    ("GET", re.compile(re.escape(INTERACTIONS) + "/" + _RECEIPT + r"\Z"), "poll"),
    ("POST", re.compile(re.escape(INTERACTIONS) + "/" + _RECEIPT + r"/cancel\Z"), "cancel"),
    ("GET", re.compile(re.escape(ORIGIN) + r"/v1beta/files/" + _FILE + r"\Z"), "file"),
    ("GET", re.compile(re.escape(ORIGIN) + r"/v1beta/files/" + _FILE + r":download\?alt=media\Z"), "download"),
)


_SAFE_CODES = frozenset("""INVALID_PERMIT INVALID_CREDENTIAL INVALID_BODY INVALID_REQUEST
ENDPOINT_DENIED RESOURCE_LIMIT REQUEST_HEADERS_DENIED INVALID_SCOPE RESPONSE_TOO_LARGE
RESPONSE_TYPE RESPONSE_HEADERS TRANSPORT_DEADLINE PERMIT_MISMATCH_OR_EXPIRED
PERMIT_ALREADY_USED PERMIT_CACHE_LIMIT PERMIT_UNAVAILABLE CREDENTIAL_PIN_MISMATCH
ORIGINAL_CREDENTIAL_UNAVAILABLE PRIVATE_SPOOL_REQUIRED SPOOL_UNAVAILABLE
UNBOUNDED_RESPONSE_READER INVALID_RESPONSE_CHUNK SPOOL_READ_MISMATCH NETWORK_DISABLED
DISPATCH_AUTHORITY_REQUIRED TRANSPORT_BUSY TRANSPORT_CLOCK INVALID_OPENER
PERMIT_CLAIM_UNAVAILABLE PERMIT_CLAIM_REFUSED INVALID_HTTP_STATUS REDIRECT_DENIED
PARTIAL_RESPONSE HTTP_OUTCOME_UNKNOWN LOCAL_TRANSPORT_REFUSAL TRANSPORT_CONTRACT_ERROR""".split())


class HTTPTransportError(ValueError):
    """Only fixed classifications; never retain raw URLs, body, key or exception."""
    def __init__(self, code, *, may_have_been_sent=False):
        self.code = code if isinstance(code, str) and code in _SAFE_CODES else "TRANSPORT_CONTRACT_ERROR"
        self.may_have_been_sent = bool(may_have_been_sent)
        super().__init__("Provider transport requires reconciliation." if self.may_have_been_sent
                         else "Provider transport refused before network dispatch.")

    def public(self):
        return {"code": self.code, "dispatch": "uncertain" if self.may_have_been_sent else "not_sent",
                "automatic_retry_allowed": False, "releases_reservation": False}


def _id(value):
    return isinstance(value, str) and bool(_ID.fullmatch(value))


@dataclass(frozen=True)
class NetworkPermit:
    """Issued by a trusted dispatcher, never by a public/model request body."""
    permit_id: str
    scope: TrustedScope
    request_digest: str
    operation: str
    credential_version: str
    provider_account_id: str
    issued_at: int
    expires_at: int

    def __post_init__(self):
        if (not isinstance(self.scope, TrustedScope) or not _id(self.permit_id)
                or not _id(self.credential_version) or not _id(self.provider_account_id)
                or not isinstance(self.request_digest, str) or not _SHA.fullmatch(self.request_digest)
                or self.operation not in {r[2] for r in _ROUTES}
                or type(self.issued_at) is not int or type(self.expires_at) is not int
                or not 0 <= self.issued_at < self.expires_at <= self.issued_at + 600):
            raise HTTPTransportError("INVALID_PERMIT")


def validate_transport_key_format(key):
    """Check the HTTPS transport's credential syntax without echoing or sending it."""
    if not isinstance(key, str) or not re.fullmatch(
            r"(?:[A-Za-z0-9_-]{16,256}|AQ\.[A-Za-z0-9_-]{20,509})", key):
        raise HTTPTransportError("INVALID_CREDENTIAL")


@dataclass(frozen=True)
class PinnedCredential:
    scope: TrustedScope
    credential_version: str
    provider_account_id: str
    api_key: str = field(repr=False, compare=False)

    def __post_init__(self):
        if (not isinstance(self.scope, TrustedScope) or not _id(self.credential_version)
                or not _id(self.provider_account_id)):
            raise HTTPTransportError("INVALID_CREDENTIAL")
        validate_transport_key_format(self.api_key)


def _strict_body(value):
    if not isinstance(value, str):
        raise HTTPTransportError("INVALID_BODY")
    try:
        raw = value.encode("utf-8")
        if not 2 <= len(raw) <= MAX_REQUEST_BYTES:
            raise ValueError()
        def pairs(items):
            output = {}
            for key, item in items:
                if key in output:
                    raise ValueError()
                output[key] = item
            return output
        def reject(_value):
            raise ValueError()
        parsed = json.loads(value, object_pairs_hook=pairs, parse_constant=reject)
        if not isinstance(parsed, dict):
            raise ValueError()
        stack = [(parsed, 0)]
        while stack:
            item, depth = stack.pop()
            if depth > 16:
                raise ValueError()
            if isinstance(item, dict):
                stack.extend((v, depth+1) for pair in item.items() for v in pair)
            elif isinstance(item, list):
                stack.extend((v, depth+1) for v in item)
            elif isinstance(item, str):
                item.encode("utf-8")
            elif isinstance(item, float) and not math.isfinite(item):
                raise ValueError()
        return raw
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPTransportError("INVALID_BODY") from None


def validate_request(request):
    if not isinstance(request, TransportRequest):
        raise HTTPTransportError("INVALID_REQUEST")
    if (not isinstance(request.url, str) or len(request.url) > 512
            or not isinstance(request.method, str) or request.allow_redirects is not False
            or not _id(request.credential_version) or not _id(request.provider_account_id)):
        raise HTTPTransportError("INVALID_REQUEST")
    operation = next((op for method, route, op in _ROUTES
                      if method == request.method and route.fullmatch(request.url)), None)
    if operation is None:
        raise HTTPTransportError("ENDPOINT_DENIED")
    maximum = MAX_MEDIA_BYTES if operation == "download" else MAX_JSON_BYTES
    if (type(request.timeout_seconds) is not int or not 1 <= request.timeout_seconds <= 60
            or type(request.maximum_bytes) is not int or not 1 <= request.maximum_bytes <= maximum):
        raise HTTPTransportError("RESOURCE_LIMIT")
    if not isinstance(request.headers, tuple) or len(request.headers) != 3:
        raise HTTPTransportError("REQUEST_HEADERS_DENIED")
    headers = {}
    for pair in request.headers:
        if (not isinstance(pair, tuple) or len(pair) != 2 or any(not isinstance(x, str) for x in pair)
                or pair[0].lower() in headers):
            raise HTTPTransportError("REQUEST_HEADERS_DENIED")
        headers[pair[0].lower()] = pair[1]
    expected = {"api-revision": API_REVISION, "content-type": "application/json",
                "accept": "video/mp4" if operation == "download" else "application/json"}
    if headers != expected:
        raise HTTPTransportError("REQUEST_HEADERS_DENIED")
    if request.method == "POST":
        body = _strict_body(request.body_json)
        if operation == "cancel" and body != b"{}":
            raise HTTPTransportError("INVALID_BODY")
    elif request.body_json is not None:
        raise HTTPTransportError("INVALID_BODY")
    return operation


def request_fingerprint(request, scope):
    operation = validate_request(request)
    if not isinstance(scope, TrustedScope):
        raise HTTPTransportError("INVALID_SCOPE")
    value = {"schema": "cutline.provider-network-request.v1", "scope": scope.to_dict(),
        "operation": operation, "method": request.method, "url": request.url,
        "headers": sorted((k.lower(), v) for k, v in request.headers),
        "body_sha256": hashlib.sha256((request.body_json or "").encode("utf-8")).hexdigest(),
        "credential_version": request.credential_version, "provider_account_id": request.provider_account_id,
        "timeout_seconds": request.timeout_seconds, "maximum_bytes": request.maximum_bytes,
        "allow_redirects": False}
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class _NoRedirects(urlrequest.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def secure_opener():
    # Unlike create_default_context(), constructing the client context directly
    # does not opt into SSLKEYLOGFILE. TLS secrets must never be logged here.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.keylog_filename = None
    context.set_alpn_protocols(["http/1.1"])
    return urlrequest.build_opener(urlrequest.ProxyHandler({}), _NoRedirects(),
                                   urlrequest.HTTPSHandler(context=context))


def _response_headers(response, *, operation, maximum):
    try:
        pairs = list(islice(response.headers.items(), 33))
        if len(pairs) > 32:
            raise ValueError()
        fields = {}
        for key, value in pairs:
            if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,100}", key)
                    or not isinstance(value, str) or len(value) > 2048
                    or any(ord(c) < 32 or ord(c) == 127 for c in value)):
                raise ValueError()
            name = key.lower()
            # This transport does not cache responses. Vary is a list-valued
            # cache selector (RFC 9110 §§5.2–5.3, 12.5.5); repeated lines are
            # valid. Count and validate each line first, then discard it.
            if name == "vary":
                continue
            if name in fields:
                raise ValueError()
            fields[name] = value
        if fields.get("content-encoding", "identity").lower() != "identity":
            raise ValueError()
        if fields.get("transfer-encoding", "chunked").lower() != "chunked":
            raise ValueError()
        length = fields.get("content-length")
        if length is not None:
            if "transfer-encoding" in fields or not re.fullmatch(r"0|[1-9][0-9]{0,9}", length):
                raise ValueError()
            length = int(length)
            if length > maximum:
                raise HTTPTransportError("RESPONSE_TOO_LARGE", may_have_been_sent=True)
        media_type = fields.get("content-type", "").split(";", 1)[0].strip().lower()
        if response.status == 200 and media_type not in (
                ("video/mp4", "application/octet-stream") if operation == "download" else ("application/json",)):
            raise HTTPTransportError("RESPONSE_TYPE", may_have_been_sent=True)
        # Return only transport fields used by the adapter, with normalized
        # values. Never forward server cookies, arbitrary headers or key echoes.
        safe = []
        if media_type in ("application/json", "video/mp4", "application/octet-stream"):
            safe.append(("Content-Type", media_type))
        if length is not None:
            safe.append(("Content-Length", str(length)))
        retry = fields.get("retry-after", "")
        if re.fullmatch(r"[0-9]{1,8}", retry):
            safe.append(("Retry-After", retry))
        return tuple(safe), length
    except (AttributeError, TypeError, ValueError) as exc:
        if isinstance(exc, HTTPTransportError):
            raise
        raise HTTPTransportError("RESPONSE_HEADERS", may_have_been_sent=True) from None


class ControlledHTTPTransport:
    """No implicit authority, automatic retries, fallback key or redirects.

    permit_issuer and claim_permit are trusted integration callbacks. Production
    must derive them from reviewed account evidence, exact quote/ledger intent,
    authenticated scope and the supervisor's current claim. Their absence is a
    refusal. The claim must be atomic and durable across processes/restarts;
    this class's additional bounded in-process cache is not that authority.
    """
    offline_fixture = False

    def __init__(self, *, enabled=False, scope=None, permit_issuer: Callable | None = None,
                 claim_permit: Callable | None = None, credential_resolver: Callable | None = None,
                 opener=None, spool_directory=None, clock=time.time, monotonic=time.monotonic):
        self.enabled, self.scope = enabled, scope
        self.permit_issuer, self.claim_permit = permit_issuer, claim_permit
        self.credential_resolver = credential_resolver
        self.opener, self.spool_directory = opener, spool_directory
        self.clock, self.monotonic = clock, monotonic
        self._used_permits, self._lock = set(), threading.Lock()

    @staticmethod
    def qualifications():
        return {"registered_with_worker": False, "live_bridge_enabled": False,
                "production_qualified": False, "strict_wall_time_qualified": False,
                "socket_timeout_seconds_maximum": 60, "deadline_checks": True,
                "remaining_gate": "Killable transport envelope including DNS, then approved live account/contract validation."}

    def _deadline(self, deadline, *, sent=False):
        now = self.monotonic()
        if not isinstance(now, (int, float)) or not math.isfinite(now) or now >= deadline:
            raise HTTPTransportError("TRANSPORT_DEADLINE", may_have_been_sent=sent)
        return deadline - now

    def _permit(self, request, operation, fingerprint):
        try:
            permit = self.permit_issuer(self.scope, fingerprint, operation)
            now = self.clock()
            if (not isinstance(permit, NetworkPermit) or not isinstance(now, (int, float)) or not math.isfinite(now)
                    or (permit.scope, permit.request_digest, permit.operation, permit.credential_version,
                        permit.provider_account_id) != (self.scope, fingerprint, operation, request.credential_version,
                                                        request.provider_account_id)
                    or not permit.issued_at <= now < permit.expires_at):
                raise HTTPTransportError("PERMIT_MISMATCH_OR_EXPIRED")
            if permit.permit_id in self._used_permits:
                raise HTTPTransportError("PERMIT_ALREADY_USED")
            if len(self._used_permits) >= MAX_PERMITS:
                raise HTTPTransportError("PERMIT_CACHE_LIMIT")
            return permit
        except Exception as exc:
            if isinstance(exc, HTTPTransportError):
                raise
            raise HTTPTransportError("PERMIT_UNAVAILABLE") from None

    def _credential(self, request):
        try:
            value = self.credential_resolver(self.scope, request.credential_version, request.provider_account_id)
            if (not isinstance(value, PinnedCredential)
                    or (value.scope, value.credential_version, value.provider_account_id) != (
                        self.scope, request.credential_version, request.provider_account_id)):
                raise HTTPTransportError("CREDENTIAL_PIN_MISMATCH")
            return value
        except Exception as exc:
            if isinstance(exc, HTTPTransportError):
                raise
            raise HTTPTransportError("ORIGINAL_CREDENTIAL_UNAVAILABLE") from None

    def _spool(self, request):
        try:
            directory = self.spool_directory
            if (not isinstance(directory, Path) or not directory.is_absolute()
                    or directory != directory.resolve(strict=True) or not directory.is_dir()
                    or stat.S_IMODE(directory.stat().st_mode) & 0o077):
                raise HTTPTransportError("PRIVATE_SPOOL_REQUIRED")
            disk_preflight(directory, required_bytes=request.maximum_bytes)
            return tempfile.TemporaryFile(mode="w+b", dir=directory)
        except Exception as exc:
            if isinstance(exc, HTTPTransportError):
                raise
            raise HTTPTransportError("SPOOL_UNAVAILABLE") from None

    def _read(self, response, request, deadline, spool):
        read = getattr(response, "read1", None)
        if not callable(read):
            raise HTTPTransportError("UNBOUNDED_RESPONSE_READER", may_have_been_sent=True)
        total, output = 0, bytearray()
        while True:
            self._deadline(deadline, sent=True)
            maximum = min(CHUNK_BYTES, request.maximum_bytes - total + 1)
            block = read(maximum)
            self._deadline(deadline, sent=True)
            if not isinstance(block, bytes) or len(block) > maximum:
                raise HTTPTransportError("INVALID_RESPONSE_CHUNK", may_have_been_sent=True)
            total += len(block)
            if total > request.maximum_bytes:
                raise HTTPTransportError("RESPONSE_TOO_LARGE", may_have_been_sent=True)
            if not block:
                break
            if spool is None:
                output.extend(block)
            else:
                spool.write(block)
        if spool is None:
            return bytes(output)
        spool.flush()
        spool.seek(0)
        result = spool.read(request.maximum_bytes + 1)
        if len(result) != total:
            raise HTTPTransportError("SPOOL_READ_MISMATCH", may_have_been_sent=True)
        return result

    def request(self, request):
        if self.enabled is not True:
            raise HTTPTransportError("NETWORK_DISABLED")
        if (not isinstance(self.scope, TrustedScope) or not callable(self.permit_issuer)
                or not callable(self.claim_permit) or not callable(self.credential_resolver)):
            raise HTTPTransportError("DISPATCH_AUTHORITY_REQUIRED")
        operation = validate_request(request)
        fingerprint = request_fingerprint(request, self.scope)
        if not self._lock.acquire(blocking=False):
            raise HTTPTransportError("TRANSPORT_BUSY")
        sent, response, spool = False, None, None
        try:
            started = self.monotonic()
            if not isinstance(started, (int, float)) or not math.isfinite(started):
                raise HTTPTransportError("TRANSPORT_CLOCK")
            deadline = started + request.timeout_seconds
            permit = self._permit(request, operation, fingerprint)
            credential = self._credential(request)
            if operation == "download":
                spool = self._spool(request)
            opener = self.opener if self.opener is not None else secure_opener()
            if not callable(getattr(opener, "open", None)):
                raise HTTPTransportError("INVALID_OPENER")
            self._deadline(deadline)
            # Consume before opening the network. A failed claim or subsequent
            # local failure does not create permission for a replacement POST.
            self._used_permits.add(permit.permit_id)
            try:
                claimed = self.claim_permit(permit)
            except Exception:
                raise HTTPTransportError("PERMIT_CLAIM_UNAVAILABLE") from None
            if claimed is not True:
                raise HTTPTransportError("PERMIT_CLAIM_REFUSED")
            if not permit.issued_at <= self.clock() < permit.expires_at:
                raise HTTPTransportError("PERMIT_MISMATCH_OR_EXPIRED")
            remaining = self._deadline(deadline)
            headers = dict(request.headers)
            headers.update({"x-goog-api-key": credential.api_key, "Accept-Encoding": "identity"})
            wire = urlrequest.Request(request.url, data=request.body_json.encode("utf-8") if request.body_json is not None else None,
                                      headers=headers, method=request.method)
            sent = True  # Once open begins, no error is proof that Google saw nothing.
            try:
                response = opener.open(wire, timeout=min(request.timeout_seconds, remaining))
            except urlerror.HTTPError as rejected:
                response = rejected  # Preserve the observed status, not an invented no-charge outcome.
            self._deadline(deadline, sent=True)
            status = getattr(response, "status", None)
            if type(status) is not int or not 100 <= status <= 599:
                raise HTTPTransportError("INVALID_HTTP_STATUS", may_have_been_sent=True)
            if 300 <= status <= 399 or response.geturl() != request.url:
                raise HTTPTransportError("REDIRECT_DENIED", may_have_been_sent=True)
            safe_headers, declared = _response_headers(response, operation=operation, maximum=request.maximum_bytes)
            body = self._read(response, request, deadline, spool)
            if declared is not None and len(body) != declared:
                raise HTTPTransportError("PARTIAL_RESPONSE", may_have_been_sent=True)
            return TransportResponse(status, body, safe_headers, request.url)
        except Exception as exc:
            if isinstance(exc, HTTPTransportError):
                if exc.may_have_been_sent != sent:
                    raise HTTPTransportError(exc.code, may_have_been_sent=sent) from None
                raise
            raise HTTPTransportError("HTTP_OUTCOME_UNKNOWN" if sent else "LOCAL_TRANSPORT_REFUSAL",
                                     may_have_been_sent=sent) from None
        finally:
            for handle in (response, spool):
                if handle is not None:
                    try:
                        handle.close()
                    except Exception:
                        pass
            self._lock.release()

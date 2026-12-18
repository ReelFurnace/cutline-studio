"""Test-only WSGI view over pre-enrolled warm #92 Review fixtures.

Never register in default startup. No cold safety, app UI or human acceptance claim.
"""
import hmac
import html
import json
import re
import sqlite3
from threading import Lock
from urllib.parse import parse_qs

from cutline.db import Conflict
from cutline.server import Studio
from cutline.v3.director_execution import DirectorExecution
from cutline.v3.execution import TrustedScope
from cutline.v3.factual_diagnostics import PrivateFactualDiagnostics, read_factual_diagnostic
from cutline.v3.review_service import ReviewService

_RUN = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
_SESSION = re.compile(r"review_session_[a-f0-9]{32}\Z")
_CLAIM = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_PATH = "/__fixture/review-caption"
_SCRIPT = _PATH + "/browser.js"
_ENDPOINT = "/api/v3/__fixture/private-caption"
_SCOPE = _ENDPOINT + "-scope"
_OWNER = TrustedScope("owner", "default")
_PROOF_HEADERS = (("X-Cutline-Workspace", "default"), ("X-Cutline-Review-Scope", "owner/default"))


def make_companion(studio, capability, reader, director, *, run, session, claims, javascript):
    if (type(studio) is not Studio or type(capability) is not PrivateFactualDiagnostics
            or type(reader) is not ReviewService or type(director) is not DirectorExecution
            or capability._studio is not studio or capability._legacy is not studio.store
            or reader.store is not director.store or reader.store.legacy is not studio.store
            or reader.scope != _OWNER or director.scope != _OWNER.to_dict()
            or type(run) is not str or _RUN.fullmatch(run) is None
            or type(session) is not str or _SESSION.fullmatch(session) is None
            or type(claims) is not tuple or not 1 <= len(claims) <= 2
            or any(type(claim) is not str or _CLAIM.fullmatch(claim) is None for claim in claims)
            or len(set(claims)) != len(claims)
            or type(javascript) is not bytes or not 1 <= len(javascript) <= 16000):
        raise ValueError("Exact warm private Review fixture enrollment is required.")
    original = studio.store
    gate = Lock()
    attributes = {"data-run": run, "data-session": session, "data-endpoint": _ENDPOINT, "data-scope-endpoint": _SCOPE}
    attr = " ".join(k + '="' + html.escape(v, quote=True) + '"' for k, v in attributes.items())
    labels = "".join('<option value="' + html.escape(claim, quote=True) + '">Caption reference '
                     + str(i) + "</option>" for i, claim in enumerate(claims, 1))
    page = (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Saved caption observation</title><script defer src="{_SCRIPT}"></script>'
            f'</head><body><main {attr}><h1>Saved caption observation</h1>'
            f'<label>Saved claim <select id="claim">{labels}</select></label>'
            f' <button type="button" id="observe">Check saved caption</button>'
            f'<p id="observation" role="status" aria-live="polite"></p>'
            f'</main></body></html>').encode()

    def owner(env):
        if (studio.store is not original or studio.accounts.public_signup is not False
                or studio.live.deployment_enabled is not False or studio.v3_offline_enabled is not True
                or studio.v3_review_ui_enabled is not True or studio.v3_director_journal_enabled is not True):
            return False
        authorization, cookie = env.get("HTTP_AUTHORIZATION", ""), env.get("HTTP_COOKIE", "")
        if (type(authorization) is not str or len(authorization) > 4096
                or type(cookie) is not str or len(cookie) > 16384):
            return False
        basic = bool(studio.credential and
                     hmac.compare_digest(authorization.encode(), studio.credential.encode()))
        if not (studio.accounts.authenticated(cookie) or basic):
            return False
        catalog = studio.tenants.workspaces(None)
        return catalog.root is original and catalog.active(cookie) == "default"

    def respond(start, status, payload, content="application/json", proof=False):
        if content == "application/json":
            payload = json.dumps(payload, separators=(",", ":")).encode()
        start(status, [("Content-Type", content), ("Content-Length", str(len(payload))),
                       ("Cache-Control", "private, no-store"), ("X-Content-Type-Options", "nosniff"),
                       ("Referrer-Policy", "no-referrer"),
                       ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                        "object-src 'none'; base-uri 'none'; form-action 'none'"),
                       *(_PROOF_HEADERS if proof else ())])
        return [payload]

    def refused(start, status="404 Not Found"):
        return respond(start, status, {"error": "Caption observation unavailable."})

    def envelope(caption=None):
        body = {"version": 1, "scope": "owner/default", "observation": "unavailable",
                "source": "not_assessed", "spoken": "not_assessed", "on_screen": "not_assessed",
                "independent_review_required": True}
        if (caption is not None and caption.kind == "retained_caption"
                and caption.caption_text_equals_declared_claim_after_cue_wrap_normalization is True
                and type(caption.start_ms) is int and type(caption.end_ms) is int
                and 0 <= caption.start_ms < caption.end_ms <= 60000):
            body.update(observation="saved_caption_match",
                        range_ms=[caption.start_ms, caption.end_ms])
        return body

    def lookup(args):
        if type(args) is not str or not 1 <= len(args) <= 512:
            raise ValueError("Use a bounded saved link.")
        requested = parse_qs(args, keep_blank_values=True, strict_parsing=True,
                             max_num_fields=3, errors="strict")
        if set(requested) != {"run", "session", "claim"} or any(len(x) != 1 for x in requested.values()):
            raise ValueError("Use the original selection.")
        return tuple(requested[k][0] for k in ("run", "session", "claim"))

    def app(env, start):
        path = env["PATH_INFO"]
        if path not in {_PATH, _SCRIPT, _ENDPOINT, _SCOPE}:
            return studio(env, start)
        if env["REQUEST_METHOD"] != "GET":
            return refused(start, "405 Method Not Allowed")
        try:
            if not owner(env):
                return refused(start)
        except (Conflict, sqlite3.Error, OSError, TypeError, ValueError):
            return refused(start)
        query = env.get("QUERY_STRING", "")
        if path in {_PATH, _SCRIPT}:
            if query:
                return refused(start)
            return respond(start, "200 OK", page if path == _PATH else javascript,
                           "text/html; charset=utf-8" if path == _PATH else "text/javascript; charset=utf-8")
        if (env.get("HTTP_X_CUTLINE_WORKSPACE") != "default"
                or env.get("HTTP_X_CUTLINE_REVIEW_SCOPE") != "owner/default"):
            return refused(start)
        if path == _SCOPE:
            if query:
                return refused(start)
            return respond(start, "200 OK", {"version": 1, "scope": "owner/default"}, proof=True)
        try:
            got_run, got_session, claim = lookup(query)
            if (got_run, got_session) != (run, session) or claim not in claims:
                return respond(start, "200 OK", envelope(), proof=True)
            if not gate.acquire(blocking=False):
                return respond(start, "200 OK", envelope(), proof=True)
            try:
                diagnostic = read_factual_diagnostic(capability, reader, director, run, session, claim)
                if not owner(env):
                    return refused(start)
                return respond(start, "200 OK", envelope(diagnostic.caption), proof=True)
            finally:
                gate.release()
        except (Conflict, sqlite3.Error, OSError, TypeError, ValueError):
            return refused(start)
    return app

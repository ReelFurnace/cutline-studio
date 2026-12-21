"""Narrow duration pilot dispatch, installed only by private V3 startup."""
from html import escape
from http import HTTPStatus
import json
import re

from . import director_draft_freeze as freeze, director_duration_adopt_frozen as adoption
from .api import APIError

_PATHS = {freeze.PATH: freeze.handle, freeze.READ_PATH: freeze.handle,
          adoption.PATH: adoption.handle, adoption.READ_PATH: adoption.handle}
_DIRECTOR = re.compile(r"/director(?:/director_job_[a-f0-9]{32})?")
_MARKER = b"<!-- director-duration-capability -->"
_OWNER_TAGS = (b'<meta name="director-account" content="owner">',
               b'<meta name="director-workspace" content="default">',
               b'<meta name="director-scope" content="default">')
_PAGE_LIMIT = 64 * 1024
_JSON_HEADERS = (("Content-Type","application/json"),("Cache-Control","private, no-store"),
                 ("X-Content-Type-Options","nosniff"),("Referrer-Policy","no-referrer"),
                 ("Content-Security-Policy","default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"))


def _respond(environ, start, invoke):
    try:
        code, document = invoke()
        scope = tuple(freeze._SCOPE_HEADERS)
    except APIError as error:
        code, document, scope = error.status, error.public(), ()
    raw = json.dumps(document).encode()
    status = HTTPStatus(code)
    start(f"{status.value} {status.phrase}",
          [*_JSON_HEADERS,("Content-Length",str(len(raw))),*scope])
    return [] if environ["REQUEST_METHOD"] == "HEAD" else [raw]


def _private_page(studio, environ, start, dispatch):
    # Stock Director remains the sole page reader and owns redirects, exact
    # Google/session/cookie-selected workspace, and scope handling. For its
    # finite, single-buffer owner/default page, add no-store display metadata
    # only after revalidating the same owner's enrolled authority. The epoch
    # is not a bearer credential or a substitute for writer-side scope checks.
    response = []
    def capture(status, headers):
        response.append((status, headers))
    result = dispatch(environ, capture)
    status, headers = response[0]
    fields = dict(headers)
    if (status == "200 OK" and fields.get("Content-Type") == "text/html; charset=utf-8"
            and fields.get("Cache-Control") == "private, no-store"
            and type(result) is list and len(result) == 1 and type(result[0]) is bytes
            and 0 < len(result[0]) <= _PAGE_LIMIT and fields.get("Content-Length") == str(len(result[0]))
            and all(result[0].count(mark) == 1 for mark in (*_OWNER_TAGS, _MARKER))):
        cookie = environ.get("HTTP_COOKIE", "")
        epoch = adoption.available(studio, cookie)
        mode = "on" if epoch else "read"
        if epoch is None:
            epoch = adoption.available(studio, cookie, read=True)
        if epoch and freeze._safe_id(epoch):
            owned = (f'<meta name="director-duration-actions" content="{mode}">'
                     f'<meta name="director-duration-authority-epoch" content="{escape(epoch, quote=True)}">').encode()
            body = result[0].replace(_MARKER, owned)
            headers = [(key, str(len(body)) if key == "Content-Length" else value) for key,value in headers]
            result = [body]
    start(status, headers)
    return result


def install(studio, *, adoption_enabled):
    """Use the existing per-Studio opt-in wrapper pattern inside its outer lock."""
    studio.v3_private_duration_freeze_enabled = True
    studio.v3_director_duration_adopt_enabled = adoption_enabled is True
    dispatch = studio._dispatch
    def duration_dispatch(environ, start):
        method, path = environ["REQUEST_METHOD"], environ["PATH_INFO"]
        if path in _PATHS:
            # Studio.__call__ still acquires its exact original lock on every
            # V3 POST before invoking this per-instance dispatcher.
            return _respond(environ, start, lambda: _PATHS[path](studio, environ))
        if (method == "GET" and _DIRECTOR.fullmatch(path) and "HTTP_AUTHORIZATION" not in environ
                and environ.get("HTTP_ORIGIN") in (None, studio.accounts.origin)
                and studio.v3_director_duration_adopt_enabled is True):
            return _private_page(studio, environ, start, dispatch)
        return dispatch(environ, start)
    studio._dispatch = duration_dispatch

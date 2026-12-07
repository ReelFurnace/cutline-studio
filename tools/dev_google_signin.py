"""Loopback-only Google OAuth smoke launcher; not part of the production image."""
from __future__ import annotations

import argparse
import html
import os
import secrets
import ssl
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from wsgiref.simple_server import make_server

from cutline.db import Store
from cutline.google_accounts import LOGIN, OAuthError, SUBJECT, GoogleAccounts, _direct_id_claims
from cutline.server import Quiet, Studio


class _LocalPin(GoogleAccounts):
    """Reuse the production token checks before accepting a local owner pin."""

    def _create_session(self, cred, row, reply, cookie_header):
        candidate = _direct_id_claims(reply.get("id_token")).get("sub")
        if not isinstance(candidate, str) or not SUBJECT.fullmatch(candidate):
            raise OAuthError(403, "Google did not verify an account identifier.")
        before = self.owner_sub
        self.owner_sub = candidate
        try:
            # Validates issuer, audience, nonce, expiry, and the preselected
            # email. The bootstrap session is written only to a scratch DB.
            super()._create_session(cred, row, reply, cookie_header)
        except Exception:
            self.owner_sub = before
            raise
        self.verified_subject = candidate
        return ""


class LocalGoogleStudio:
    def __init__(self, scratch, origin, *, client_id, client_secret, owner_email,
                 transport=None):
        self.scratch = Path(scratch)
        self.origin = origin
        self.authority = urlsplit(origin).netloc
        self.email = owner_email.strip().casefold()
        if not self.email or "@" not in self.email or any(c.isspace() for c in self.email):
            raise ValueError("Set REELFURNACE_DEV_OWNER_EMAIL to the intended local Google account.")
        self.transport = transport
        self.app = None
        self.settings = None
        self.login_env = {
            "CUTLINE_PUBLIC_ORIGIN": origin,
            "CUTLINE_GOOGLE_CLIENT_ID": client_id,
            "CUTLINE_GOOGLE_CLIENT_SECRET": client_secret,
            "CUTLINE_GOOGLE_OWNER_EMAIL": self.email,
            "CUTLINE_GOOGLE_OWNER_SUB": secrets.token_hex(16),
        }
        self.pin = _LocalPin(Store(self.scratch / "identity"), env=self.login_env, transport=transport)
        if not self.pin.login_enabled:
            raise ValueError("Set the separate development OAuth Web client ID and secret.")

    def _real_studio(self):
        settings = {
            **self.login_env,
            "CUTLINE_GOOGLE_OWNER_SUB": self.pin.verified_subject,
            "CUTLINE_STORAGE_ENCRYPTION_KEY": secrets.token_urlsafe(32) + "=",
            "CUTLINE_PUBLIC_SIGNUP": "1",
            "CUTLINE_PUBLIC_LIVE": "0",
            "CUTLINE_ENABLE_LIVE": "0",
        }
        # Do not inherit production credentials, enabled providers, or paths.
        # Nothing runs concurrently: the loopback WSGI server is single-threaded.
        self.settings = {**{k: v for k, v in os.environ.items()
                             if not k.startswith("CUTLINE_")}, **settings}
        with patch.dict(os.environ, self.settings, clear=True):
            app = Studio(Store(self.scratch / "studio", allow_legacy_key=False), None)
        if self.transport:
            app.accounts._transport = self.transport
        return app

    @staticmethod
    def _response(start, status, body=b"", extra=()):
        start(status, [("Content-Type", "text/html; charset=utf-8"),
                       ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                       ("Referrer-Policy", "no-referrer"),
                       ("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"),
                       *extra])
        return [body]

    def __call__(self, env, start):
        if env.get("HTTP_HOST", "").lower() != self.authority or env.get("wsgi.url_scheme") != "https":
            return self._response(start, "400 Bad Request", b"Use the exact HTTPS localhost URL.")
        if self.app is not None:
            with patch.dict(os.environ, self.settings, clear=True):
                return self.app(env, start)
        if env["REQUEST_METHOD"] != "GET":
            return self._response(start, "405 Method Not Allowed")
        path = env["PATH_INFO"]
        if path == "/auth/google/start":
            location, cookie = self.pin.begin(LOGIN, env.get("HTTP_COOKIE", ""))
            return self._response(start, "303 See Other", extra=(("Location", location), ("Set-Cookie", cookie)))
        if path == "/auth/google/callback":
            try:
                _, cookies = self.pin.finish(LOGIN, env.get("HTTP_COOKIE", ""),
                                             parse_qs(env.get("QUERY_STRING", ""), max_num_fields=20))
                self.app = self._real_studio()
            except (ValueError, OAuthError):
                return self._response(start, "400 Bad Request",
                                      b'Local owner verification failed. <a href="/">Try again</a>.')
            # Do not forward the scratch owner's session to the actual studio.
            return self._response(start, "303 See Other",
                                  extra=(("Location", "/sign-in"), ("Set-Cookie", cookies[0])))
        if path not in ("/", "/sign-in"):
            return self._response(start, "404 Not Found")
        return self._response(start, "200 OK", (
            '<!doctype html><html lang="en"><meta charset="utf-8"><title>ReelFurnace local sign-in</title>'
            '<h1>ReelFurnace local sign-in</h1>'
            f'<p>First, verify {html.escape(self.email)} to pin the owner of this temporary studio.</p>'
            '<p>After verification, sign in again to test the regular login. '
            'Paid generation and YouTube are disabled.</p>'
            '<a href="/auth/google/start">Verify local owner with Google</a></html>'
        ).encode("utf-8"))


def serve(server, context, app):
    def https_app(env, start):
        # WSGI's built-in handler otherwise labels TLS-wrapped sockets as HTTP.
        env["wsgi.url_scheme"] = "https"
        return app(env, start)

    server.set_app(https_app)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cert", required=True, help="Trusted localhost TLS certificate")
    parser.add_argument("--key", required=True, help="Local TLS key")
    parser.add_argument("--port", type=int, default=8443)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Use a localhost port between 1024 and 65535.")
    origin = f"https://localhost:{args.port}"
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(args.cert, args.key)
    with tempfile.TemporaryDirectory(prefix="reelfurnace-google-dev-") as scratch:
        try:
            app = LocalGoogleStudio(
                scratch, origin, client_id=os.environ.get("REELFURNACE_DEV_GOOGLE_CLIENT_ID", ""),
                client_secret=os.environ.get("REELFURNACE_DEV_GOOGLE_CLIENT_SECRET", ""),
                owner_email=os.environ.get("REELFURNACE_DEV_OWNER_EMAIL", ""),
            )
        except ValueError as error:
            parser.error(str(error))
        with make_server("127.0.0.1", args.port, app, handler_class=Quiet) as server:
            print(f"Open {origin}/sign-in. Closing this process discards local data.", file=sys.stderr, flush=True)
            try:
                serve(server, tls, app)
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()

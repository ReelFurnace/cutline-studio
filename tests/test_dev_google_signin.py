import base64
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
from wsgiref.simple_server import make_server

from cutline.google_accounts import TOKEN_URL
from cutline.server import Quiet
from tools.dev_google_signin import LocalGoogleStudio, serve


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


@unittest.skipUnless(shutil.which("openssl"), "requires openssl for the localhost TLS fixture")
class LocalGoogleSignIn(unittest.TestCase):
    def test_https_login_owner_and_member_without_production_dependencies(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            key, cert = base / "tls.key", base / "tls.crt"
            subprocess.run([
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-days", "1", "-nodes",
                "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                "-keyout", str(key), "-out", str(cert),
            ], check=True, capture_output=True)
            server = make_server("127.0.0.1", 0, lambda *_: [], handler_class=Quiet)
            self.addCleanup(server.server_close)
            port = server.server_port
            origin = f"https://localhost:{port}"
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert, key)
            trusted = ssl.create_default_context(cafile=str(cert))
            client_id = "local-harness.apps.googleusercontent.com"
            replies = []
            calls = []

            def transport(url, *, post):
                calls.append(url)
                self.assertEqual(url, TOKEN_URL)
                self.assertEqual(post["redirect_uri"], origin + "/auth/google/callback")
                self.assertEqual(post["client_secret"], "isolated-fixture-secret")
                self.assertTrue(post["code_verifier"])
                return replies.pop(0)

            app = LocalGoogleStudio(base / "scratch", origin, client_id=client_id,
                                    client_secret="isolated-fixture-secret",
                                    owner_email="local-dev@example.test", transport=transport)
            worker = threading.Thread(target=serve, args=(server, ctx, app), daemon=True)
            worker.start()

            def get(path, *, cookie=None, host=None, data=None, scope=None):
                headers = {}
                if cookie is not None:
                    headers["Cookie"] = cookie
                if host is not None:
                    headers["Host"] = host
                if data is not None:
                    headers.update({"Content-Type": "application/json", "Origin": origin,
                                    "X-Cutline-Intent": "studio", "X-Cutline-Workspace": scope})
                with closing(http.client.HTTPSConnection("localhost", port, context=trusted, timeout=3)) as conn:
                    conn.request("GET" if data is None else "POST", path, headers=headers,
                                 body=None if data is None else json.dumps(data))
                    res = conn.getresponse()
                    return res.status, dict(res.getheaders()), res.read(), res.headers.get_all("Set-Cookie", [])

            def login(subject, email):
                status, headers, _, cookies = get("/auth/google/start")
                self.assertEqual(status, 303)
                self.assertIn("HttpOnly; Secure; SameSite=Lax", cookies[0])
                query = parse_qs(urlsplit(headers["Location"]).query)
                self.assertEqual(query["scope"], ["openid email"])
                self.assertEqual(query["code_challenge_method"], ["S256"])
                now = int(time.time())
                claims = {
                    "iss": "https://accounts.google.com", "aud": client_id, "sub": subject,
                    "email": email, "email_verified": True, "nonce": query["nonce"][0],
                    "iat": now, "exp": now + 60,
                }
                replies.append({"id_token": ".".join(
                    (b64(b'{"alg":"RS256"}'), b64(json.dumps(claims).encode()), "fakesig"))})
                return get("/auth/google/callback?" + urlencode({"code": "fake", "state": query["state"][0]}),
                           cookie=cookies[0].partition(";")[0])

            try:
                with patch.dict(os.environ, {
                    "CUTLINE_ENABLE_LIVE": "1", "CUTLINE_PUBLIC_LIVE": "1",
                    "CUTLINE_GEMINI_KEY": "never-use-this-fixture-as-dev-key",
                }):
                    self.assertEqual(get("/auth/google/start", host="rebind.invalid")[0], 400)
                    self.assertEqual(get("/sign-in")[0], 200)
                    self.assertEqual(login("another-sub", "another@example.test")[0], 400)
                    self.assertIsNone(app.app)
                    status, headers, body, cookies = login("owner-stable-sub", "local-dev@example.test")
                    self.assertEqual((status, headers["Location"]), (303, "/sign-in"))
                    self.assertEqual(len(cookies), 1)
                    self.assertNotIn(b"owner-stable-sub", body)
                    page=get("/sign-in")[2]
                    self.assertIn(b'href="/auth/google/start"',page)
                    self.assertNotIn(b"Use the owner password",page)
                    status, headers, _, cookies = login("owner-stable-sub", "local-dev@example.test")
                    self.assertEqual(status, 303)
                    owner = cookies[1].partition(";")[0]
                    self.assertEqual(get("/create", cookie=owner)[0], 200)
                    settings = json.loads(get("/api/settings", cookie=owner)[2])
                    self.assertTrue(settings["account"]["signed_in_with_google"])
                    self.assertTrue(settings["account_connected"])
                    self.assertNotIn("member_account",settings)
                    self.assertFalse(settings["live"])
                    self.assertFalse(settings["key_configured"])
                    status, _, _, cookies = login("member-sub", "member@example.test")
                    self.assertEqual(status, 303)
                    member = cookies[1].partition(";")[0]
                    self.assertEqual(get("/create", cookie=member)[1]["Location"], "/onboarding")
                    self.assertEqual(get("/onboarding", cookie=member)[0], 200)
                    member_settings = json.loads(get("/api/settings", cookie=member)[2])
                    self.assertTrue(member_settings["onboarding_required"])
                    self.assertTrue(member_settings["account_connected"])
                    self.assertNotIn("member_account",member_settings)
                    self.assertNotEqual(member_settings["workspace_scope"],settings["workspace_scope"])
                    scope = member_settings["workspace_scope"]
                    status, _, _, _ = get("/api/settings", cookie=member, scope=scope, data={
                        "name": "Local workspace", "brief": "Shorts about curious chemistry.",
                        "voice": "Kore", "cap": 550,
                    })
                    self.assertEqual(status, 200)
                    self.assertEqual(get("/create", cookie=member)[0], 200)
                    admission = json.loads(get("/api/runs", cookie=member)[2])
                    self.assertFalse(admission["key_configured"])
                    self.assertFalse(admission["live"])
                    self.assertEqual(calls, [TOKEN_URL] * 4)
                    self.assertEqual(os.environ["CUTLINE_ENABLE_LIVE"], "1")
            finally:
                server.shutdown()
                worker.join(timeout=3)

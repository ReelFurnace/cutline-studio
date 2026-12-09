"""Independent account-pin regressions for the human-review UI increment.

Only verified member identity is injected at the existing authentication seam.
Requests use the actual WSGI routing, workspace catalog and V3 persistence; all
data is disposable. These tests do not attest human viewing or use a browser.
"""
import base64
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from tools.v3_render_fixture import fixture_manifest


class ReviewUIAccountPins(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        environment = patch.dict("os.environ", {
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1",
            "CUTLINE_ENABLE_LIVE": "0",
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        network = patch("socket.socket", side_effect=AssertionError("Offline review test cannot use network"))
        network.start()
        self.addCleanup(network.stop)
        self.store = Store(Path(directory.name) / "studio")
        self.studio = Studio(self.store, "independent-review-fixture")
        self.auth = "Basic " + base64.b64encode(b"owner:independent-review-fixture").decode()
        self.members = ("a" * 32, "b" * 32)
        self.studio.accounts.authenticated = lambda cookie: False
        self.studio.accounts.member = lambda cookie: cookie if cookie in self.members else None
        self.studio.accounts.members = lambda: self.members
        self.studio.tenants.members = self.studio.accounts.members
        for member in self.members:
            self.studio.tenants.workspaces(member).store("default").save_workspace({
                "name": "Review fixture", "brief": "Explain motion", "voice": "Kore", "cap": 550,
            })

    def call(self, url, *, member=None, pin=None, data=None, native=False, anonymous=False):
        parsed = urlsplit(url)
        raw = json.dumps(data or {}).encode()
        env = {
            "PATH_INFO": parsed.path, "QUERY_STRING": parsed.query,
            "REQUEST_METHOD": "GET" if data is None else "POST",
            "HTTP_AUTHORIZATION": "" if member or anonymous else self.auth,
            "HTTP_COOKIE": member or "", "HTTP_HOST": "localhost", "wsgi.url_scheme": "http",
            "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(raw)),
            "wsgi.input": BytesIO(raw), "HTTP_X_CUTLINE_INTENT": "studio",
        }
        if not native:
            env.update(HTTP_X_CUTLINE_WORKSPACE="default",
                       HTTP_X_CUTLINE_REVIEW_SCOPE=pin or (member or "owner") + "/default")
        metadata = []
        body = b"".join(self.studio(env, lambda status, headers: metadata.extend([
            int(status.split()[0]), dict(headers),
        ])))
        return metadata[0], metadata[1], body

    def test_same_workspace_account_switch_holds_old_header_and_native_pins(self):
        plan_result = self.call("/api/v3/plans", data={
            "api_version": API_VERSION, "mode": "offline", "manifest": fixture_manifest(2),
        })
        self.assertEqual(plan_result[0], 200, plan_result[2])
        plan = json.loads(plan_result[2])
        admitted = self.call("/api/v3/runs", data={
            "api_version": API_VERSION, "plan_id": plan["plan_id"],
            "request_id": "independent-owner-run", "confirmed_offline": True,
        })
        self.assertEqual(admitted[0], 201, admitted[2])
        run_id = json.loads(admitted[2])["id"]
        old_account = "owner"
        for member in self.members:
            stale_pin = old_account + "/default"
            urls = ("/reviews/" + run_id, "/api/v3/runs/" + run_id,
                    "/api/v3/exports/00000000-0000-4000-8000-000000000000")
            for url in urls:
                for native in (False, True):
                    with self.subTest(member=member, url=url, native=native):
                        query = "?" + urlencode({"workspace_scope": "default", "review_scope": stale_pin}) if native else ""
                        status, headers, body = self.call(url + query, member=member, pin=stale_pin, native=native)
                        self.assertEqual(status, 409, body)
                        self.assertEqual(json.loads(body)["code"], "WORKSPACE_CHANGED")
                        self.assertNotIn(run_id.encode(), body)
                        self.assertIn("no-store", headers["Cache-Control"])
            rejected = self.call("/api/v3/runs/" + run_id + "/review-sessions", member=member,
                                 pin=stale_pin, data={"api_version": API_VERSION, "request_id": "stale-account"})
            self.assertEqual(rejected[0], 409, rejected[2])
            self.assertEqual(json.loads(rejected[2])["code"], "WORKSPACE_CHANGED")
            # The matching new pin names only the already authenticated account.
            # It cannot make that account read the owner's saved run.
            current = self.call("/api/v3/runs", member=member)
            self.assertEqual(current[0], 200, current[2])
            self.assertEqual(json.loads(current[2])["runs"], [])
            self.assertEqual(current[1]["X-Cutline-Workspace"], "default")
            self.assertEqual(current[1]["X-Cutline-Review-Scope"], member + "/default")
            self.assertEqual(self.call("/api/v3/runs/" + run_id, member=member)[0], 404)
            page = self.call("/reviews", member=member)
            self.assertEqual(page[0], 200, page[2])
            self.assertIn(('name="review-account" content="' + member + '"').encode(), page[2])
            old_account = member
        self.assertEqual(json.loads(self.call("/api/v3/runs/" + run_id)[2])["id"], run_id)
        for store in (self.store, *(self.studio.tenants.workspaces(m).store("default") for m in self.members)):
            with store.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_scope_pins_do_not_authenticate_an_anonymous_local_studio(self):
        self.studio = Studio(self.store, "")
        for path in ("/reviews", "/api/v3/capabilities", "/api/v3/runs"):
            with self.subTest(path=path):
                status, _, body = self.call(path, pin="owner/default", anonymous=True)
                self.assertEqual(status, 401, body)


if __name__ == "__main__":
    unittest.main()

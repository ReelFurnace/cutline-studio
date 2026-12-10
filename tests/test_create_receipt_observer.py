"""Gated authenticated Create bootstrap; no changed write/receipt endpoint."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline import server
import test_admission_recovery as admission_fixture
import test_frontend_assets as asset_fixture


class CreateReceiptBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.fixture = admission_fixture.AdmissionRoutes()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.environment = patch.dict("os.environ", {"CUTLINE_CREATE_RECEIPT_OBSERVER": "1",
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_DIRECTOR_JOURNAL": "1"})
        self.environment.start(); self.addCleanup(self.environment.stop)
        self.fixture.restart()
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.web = Path(temporary.name)
        (self.web / "index.html").write_bytes((server.WEB / "index.html").read_bytes())
        asset_fixture.create_build(self.web / "plan-inspector-build")
        web = patch.object(server, "WEB", self.web)
        web.start(); self.addCleanup(web.stop)

    def request(self, cookie=None, query=""):
        status, headers = [], []
        raw = b"".join(self.fixture.studio({"PATH_INFO": "/create", "REQUEST_METHOD": "GET",
            "HTTP_COOKIE": cookie if cookie is not None else self.fixture.accounts[0],
            "QUERY_STRING": query, "wsgi.input": BytesIO(b"")}, lambda s, h: (status.append(s), headers.extend(h))))
        return int(status[0].split()[0]), dict(headers), raw

    def test_trusted_scope_only_and_same_single_manifest_entry(self):
        code, headers, body = self.request()
        self.assertEqual(code, 200)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertIn(b'id="create-receipt-root"', body)
        self.assertIn(('name="create-receipt-account" content="' + self.fixture.accounts[0] + '"').encode(), body)
        self.assertIn(('name="create-receipt-scope" content="' + self.fixture.accounts[0] + '/default"').encode(), body)
        self.assertIn(b'name="create-receipt-workspace" content="default"', body)
        self.assertEqual(body.count(b'type="module"'), 1)
        self.assertIn(asset_fixture.SCRIPT.encode(), body)
        for secret in (b"offline-not-a-real-provider-key", b"STORAGE_ENCRYPTION_KEY", b"@"):
            self.assertNotIn(secret, body)
        self.assertIn(b'id="check-submission"', body)
        self.assertIn(b'<script defer src="/studio.js"></script>', body)

    def test_second_account_never_receives_first_accounts_bootstrap(self):
        first = self.fixture.accounts[0].encode()
        code, _, body = self.request(self.fixture.accounts[1])
        self.assertEqual(code, 200); self.assertNotIn(first, body)
        self.assertIn(self.fixture.accounts[1].encode(), body)

    def test_stale_pinned_link_holds_without_rendering_old_bootstrap(self):
        code, _, body = self.request(self.fixture.accounts[1], "workspace_scope=" + self.fixture.accounts[0] + "/default")
        self.assertEqual(code, 409)
        self.assertNotIn(b"create-receipt-root", body)
        self.assertNotIn(self.fixture.accounts[0].encode(), body)

    def test_signin_required_and_default_off(self):
        code, headers, body = self.request("")
        self.assertEqual(code, 303); self.assertEqual(headers["Location"], "/sign-in")
        self.assertNotIn(b"create-receipt-root", body)
        for environment in ({"CUTLINE_CREATE_RECEIPT_OBSERVER": "0"}, {"CUTLINE_V3_DIRECTOR_JOURNAL": "0"}):
            with patch.dict("os.environ", environment):
                self.fixture.restart()
                code, _, body = self.request()
                self.assertEqual(code, 200); self.assertNotIn(b'id="create-receipt-root"', body)
                self.assertNotIn(b'name="create-receipt-account"', body)
                self.assertNotIn(b'type="module"', body)

    def test_unavailable_or_extra_entry_build_preserves_original_create(self):
        manifest = self.web / "plan-inspector-build/.vite/manifest.json"
        for raw in ('{}', '{"src/main.tsx": {}, "other.tsx": {}}'):
            manifest.write_text(raw)
            code, _, body = self.request()
            self.assertEqual(code, 200)
            self.assertNotIn(b'id="create-receipt-root"', body)
            self.assertIn(b'id="check-submission"', body)
            self.assertIn(b'id="new"', body)

    def test_page_reads_never_create_runs_or_provider_ledger_rows(self):
        self.request(); self.request(self.fixture.accounts[1])
        for account in self.fixture.accounts:
            with self.fixture.store(account).tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

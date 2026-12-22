"""S3 #100 legacy stock readback: preserve saved contracts and older output."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

from cryptography.fernet import Fernet

from cutline import providers, saved_contract
from cutline.db import Store
from cutline.server import Studio
from tools.legacy_browser_fixture import FIXTURE_KEY, Fixture, PASSWORD

# HTTP byte sentinels only, not a claim that they are playable media.
VIDEO = b"retained older export bytes (synthetic transport fixture)"
CAPTIONS = b"WEBVTT\n\n00:00:00.000 --> 00:00:03.000\nSaved fixture caption\n"
TEMPORARY = b"unfinished sibling must not appear as a finished export"
TABLES = ("runs", "steps", "submissions", "events", "budget_records", "replaced_attempts")


class LegacyReviewRestartContract(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE": "0",
            "CUTLINE_STORAGE_ENCRYPTION_KEY": Fernet.generate_key().decode()}, clear=True))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("Legacy read fixture may not use a socket")))
        for name in ("gemini", "submit", "poll", "download"):
            self.enterContext(patch.object(providers.Live, name,
                              side_effect=AssertionError("Legacy read fixture may not use a provider")))
        self.store = Store(self.home, allow_legacy_key=False)
        self.studio = Studio(self.store, PASSWORD)
        self.fixture = Fixture(self.studio, paid_dialog=False, blocked=[])
        self.fixture.set_key(FIXTURE_KEY + "-original-history")
        self.prior = self.fixture.saved_run("local")
        self.held = self.fixture.saved_run("accepted")
        self.fixture.set_key(FIXTURE_KEY + "-current-history")
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='review', public_error=NULL WHERE id=?", (self.prior,))
            self.original_pin = cx.execute("SELECT provider_key_version FROM runs WHERE id=?", (self.held,)).fetchone()[0]
            self.assertTrue(self.original_pin)
            self.assertEqual(cx.execute("SELECT provider_key_version FROM runs WHERE id=?", (self.prior,)).fetchone()[0],
                             self.original_pin)
        (self.home / self.prior / "video.mp4").write_bytes(VIDEO)
        (self.home / self.prior / "captions.vtt").write_bytes(CAPTIONS)
        (self.home / self.held / "video.mp4").write_bytes(TEMPORARY)
        self.prior_sha = hashlib.sha256(VIDEO).hexdigest()
        self.original_receipt = self.receipt(self.store)
        self.assertEqual(self.original_receipt[0], "accepted")
        self.assertTrue(self.original_receipt[1])
        self.assertFalse(self.studio.live.deployment_enabled)
        self.assertIsNone(self.studio.worker)
        self.assertIsNone(self.studio.supervisor)

    def reopen(self):
        store = Store(self.home, require_existing=True, allow_legacy_key=False)
        studio = Studio(store, PASSWORD)
        self.assertFalse(studio.live.deployment_enabled)
        self.assertIsNone(studio.worker)
        self.assertIsNone(studio.supervisor)
        return studio

    def get(self, app, path, *, method="GET", workspace=None, range_=None, signed=True):
        environ = {}
        setup_testing_defaults(environ)
        environ.update(PATH_INFO=path, REQUEST_METHOD=method, QUERY_STRING="")
        if signed:
            environ["HTTP_AUTHORIZATION"] = app.credential
        if workspace is not None:
            environ["HTTP_COOKIE"] = "reelfurnace-workspace=" + workspace
        if range_ is not None:
            environ["HTTP_RANGE"] = range_
        meta = []
        body = app(environ, lambda status, headers: meta.append((int(status.split()[0]), dict(headers))))
        try:
            rendered = b"".join(body)
        finally:
            if hasattr(body, "close"):
                body.close()
        self.assertEqual(len(meta), 1)
        status, headers = meta[0]
        self.assertEqual(headers["Cache-Control"], "no-store")
        return status, headers, rendered

    def detail(self, app, run):
        status, _, payload = self.get(app, "/api/runs/" + run)
        self.assertEqual(status, 200)
        view = json.loads(payload)
        self.assertEqual((view["id"], view["execution_revision_id"]), (run, run))
        self.assertEqual(view["execution_schema"], saved_contract.LEGACY)
        self.assertEqual(view["api_version"], "cutline.api.legacy.v1")
        self.assertEqual(view["action_version"], saved_contract.ACTION)
        for field in ("provider_key_version", "provider_models", "manifest"):
            self.assertNotIn(field, view)
        self.assertNotIn(self.original_pin.encode(), payload)
        self.assertNotIn(self.original_receipt[1].encode(), payload)
        return view

    def receipt(self, store):
        with store.tx(False) as cx:
            return tuple(cx.execute("SELECT state,request_id,ceiling FROM steps WHERE run_id=? AND name='shot 1'",
                                    (self.held,)).fetchone())

    @staticmethod
    def rows(store):
        with store.tx(False) as cx:
            return {table: tuple(map(tuple, cx.execute("SELECT * FROM " + table + " ORDER BY rowid")))
                    for table in TABLES}

    def assert_prior_download(self, app):
        path = "/api/runs/" + self.prior
        status, headers, video = self.get(app, path + "/video")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "video/mp4")
        self.assertEqual(hashlib.sha256(video).hexdigest(), self.prior_sha)
        status, headers, part = self.get(app, path + "/video", range_="bytes=4-12")
        self.assertEqual((status, part), (206, VIDEO[4:13]))
        self.assertEqual(headers["Content-Range"], f"bytes 4-12/{len(VIDEO)}")
        status, headers, empty = self.get(app, path + "/video", method="HEAD")
        self.assertEqual((status, headers["Content-Length"], empty), (200, str(len(VIDEO)), b""))
        status, headers, captions = self.get(app, path + "/captions")
        self.assertEqual((status, headers["Content-Type"], captions), (200, "text/vtt; charset=utf-8", CAPTIONS))

    def test_legacy_read_after_reopen_keeps_original_plan_and_exact_prior_export(self):
        before = self.rows(self.store)
        first = self.detail(self.studio, self.prior)
        self.assertEqual(first["state"], "review")
        self.assertEqual([beat["beat"] for beat in first["storyboard"]], [1, 2, 3, 4])
        self.assertFalse(first["actions"]["resume"]["eligible"])
        self.assert_prior_download(self.studio)
        reopened = self.reopen()
        self.assertEqual(self.detail(reopened, self.prior), first)
        self.assert_prior_download(reopened)
        self.assertEqual(self.rows(reopened.store), before)

    def test_reopen_keeps_accepted_receipt_and_failed_sibling_does_not_republish_output(self):
        before = self.rows(self.store)
        original = self.detail(self.studio, self.held)
        self.assertEqual((original["state"], original["actions"]["resume"]["kind"]), ("hold", "poll"))
        self.assertTrue(original["actions"]["resume"]["eligible"])
        self.assertFalse(original["actions"]["replace"]["eligible"])
        self.assertEqual(self.detail(self.reopen(), self.held), original)
        self.assertEqual(self.receipt(self.store), self.original_receipt)
        self.assertEqual(self.rows(self.store), before)
        # This transition is seeded only by the test; no HTTP action or worker
        # is invoked. The original receipt, old export and settled charge stay.
        self.store.transition(self.held, "shot 1", "rejected", reason="Synthetic retained rejection")
        failed_rows = self.rows(self.store)
        reopened = self.reopen()
        failed = self.detail(reopened, self.held)
        self.assertEqual(failed["state"], "hold")
        self.assertEqual(failed["exposure"], original["exposure"])
        self.assertEqual(failed["actions"]["resume"]["reason_code"], "REPLACEMENT_REQUIRED")
        self.assertEqual(failed["actions"]["replace"]["reason_code"], "LIVE_PAUSED")
        self.assertFalse(failed["actions"]["replace"]["eligible"])
        self.assertNotIn("quote", failed["actions"]["replace"])
        receipt = self.receipt(reopened.store)
        self.assertEqual(receipt, ("rejected", *self.original_receipt[1:]))
        self.assertEqual(self.get(reopened, "/api/runs/" + self.held + "/video")[0], 404)
        self.assertEqual((self.home / self.held / "video.mp4").read_bytes(), TEMPORARY)
        self.assert_prior_download(reopened)
        self.assertEqual(self.rows(reopened.store), failed_rows)

    def test_a_different_workspace_or_unsigned_session_cannot_reopen_legacy_history(self):
        other = self.studio.workspaces.create("Distinct legacy history workspace")
        before = self.rows(self.store)
        reopened = self.reopen()
        for suffix in ("", "/video", "/captions"):
            path = "/api/runs/" + self.prior + suffix
            status, _, body = self.get(reopened, path, workspace=other)
            self.assertEqual(status, 404)
            self.assertNotIn(VIDEO, body)
            self.assertNotIn(CAPTIONS, body)
            self.assertEqual(self.get(reopened, path, signed=False)[0], 401)
        self.assert_prior_download(reopened)
        self.assertEqual(self.rows(reopened.store), before)


if __name__ == "__main__":
    unittest.main()

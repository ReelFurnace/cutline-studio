"""S3 #99 stock legacy Library pagination; evidence only, not export acceptance."""
import base64
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

from cutline.db import Store
from cutline.server import Studio

# Keep ID order deliberately different from insertion order, so an id-sort
# regression cannot pass a tied-time fixture because IDs happened to ascend.
TIED = 1700000000
TIED_IDS = tuple(f"00000000-0000-4000-8000-{((i * 37) % 67):012d}" for i in range(1, 63))
NEWEST = "00000000-0000-4000-8000-999999999901"
EXCLUDED = ("00000000-0000-4000-8000-999999999902", "00000000-0000-4000-8000-999999999903")
AUTH = "Basic " + base64.b64encode(b"owner:local-library-contract-fixture").decode("ascii")


class LibraryPagingContract(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {
            "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_PUBLIC_LIVE": "0", "CUTLINE_PUBLIC_SIGNUP": "0",
        }, clear=True))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("Library fixture may not use a socket")))
        self.store = Store(home)
        self.studio = Studio(self.store, "local-library-contract-fixture")
        self.assertFalse(self.studio.live.deployment_enabled)
        self.assertIsNone(self.studio.worker)
        with self.store.tx() as cx:
            for ordinal, run_id in enumerate(TIED_IDS):
                self._seed(cx, run_id, TIED, "review" if ordinal % 2 == 0 else "approved")
                if ordinal == 19:
                    self._seed(cx, EXCLUDED[0], TIED, "hold")
            self._seed(cx, EXCLUDED[1], TIED + 2, "running")
        self.assertEqual(len(set(TIED_IDS)), 62)
        self.addCleanup(self.assert_unbilled)

    def assert_unbilled(self):
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    @staticmethod
    def _seed(cx, run_id, created, state):
        cx.execute("INSERT INTO runs(id,state,topic,voice,mode,cap,created) VALUES (?,?,?,?,?,?,?)",
                   (run_id, state, "Private synthetic paging fixture", "Kore", "fixture", 0, created))

    def get(self, before=None, *, workspace=None, signed=True, path="/api/library"):
        environ = {}
        setup_testing_defaults(environ)
        environ.update(PATH_INFO=path, REQUEST_METHOD="GET",
                       QUERY_STRING=urlencode({"before": before}) if before else "")
        if signed:
            environ["HTTP_AUTHORIZATION"] = AUTH
        if workspace is not None:
            environ["HTTP_COOKIE"] = "reelfurnace-workspace=" + workspace
        meta = []
        response = self.studio(environ, lambda status, headers: meta.append((status, dict(headers))))
        try:
            data = json.loads(b"".join(response))
        finally:
            if hasattr(response, "close"):
                response.close()
        self.assertEqual(len(meta), 1)
        status, headers = meta[0]
        self.assertEqual(headers["Cache-Control"], "no-store")
        return int(status.split()[0]), data

    def page(self, expected, before=None, *, next_before=None):
        status, page = self.get(before)
        self.assertEqual(status, 200)
        self.assertEqual((page["workspace_scope"], page["workspace_id"]), ("default", "default"))
        self.assertEqual([row["id"] for row in page["runs"]], list(expected))
        self.assertEqual(page["next_before"], next_before)
        self.assertTrue(all(row["state"] in {"review", "approved"} for row in page["runs"]))
        return page

    def held_cursor(self, marker, *, workspace=None):
        status, value = self.get(marker, workspace=workspace)
        self.assertEqual(status, 404)
        self.assertEqual(value, {"error": "This library page is no longer available. Reload to start again.",
                                 "code": "LIBRARY_CURSOR_UNAVAILABLE"})

    def test_exact_tied_pages_are_stable_across_a_newer_insert(self):
        expected = tuple(reversed(TIED_IDS))
        first = self.page(expected[:30], next_before=expected[29])
        self.assertTrue(all(row["created"] == TIED for row in first["runs"]))
        with self.store.tx() as cx:
            self._seed(cx, NEWEST, TIED + 1, "review")
        second = self.page(expected[30:60], first["next_before"], next_before=expected[59])
        third = self.page(expected[60:], second["next_before"])
        observed = [row["id"] for page in (first, second, third) for row in page["runs"]]
        self.assertEqual(observed, list(expected))
        self.assertEqual(len(set(observed)), 62)
        self.assertNotIn(NEWEST, observed)
        self.assertTrue(set(observed).isdisjoint(EXCLUDED))
        self.page((NEWEST, *expected[:29]), next_before=expected[28])

    def test_cursor_state_changes_require_restart_but_interior_hold_is_filtered(self):
        expected = list(reversed(TIED_IDS))
        first = self.page(expected[:30], next_before=expected[29])
        interior = expected[36]
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='hold' WHERE id=?", (interior,))
        eligible = [run for run in expected if run != interior]
        self.page(eligible[30:60], first["next_before"], next_before=eligible[59])
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='hold' WHERE id=?", (first["next_before"],))
        self.held_cursor(first["next_before"])
        eligible.remove(first["next_before"])
        restarted = self.page(eligible[:30], next_before=eligible[29])
        with self.store.tx() as cx:
            cx.execute("DELETE FROM runs WHERE id=?", (restarted["next_before"],))
        self.held_cursor(restarted["next_before"])
        eligible.remove(restarted["next_before"])
        self.page(eligible[:30], next_before=eligible[29])

    def test_signed_workspace_scope_keeps_foreign_cursor_out_of_the_page(self):
        expected = tuple(reversed(TIED_IDS))
        first = self.page(expected[:30], next_before=expected[29])
        self.assertEqual(self.get(signed=False)[0], 401)
        self.assertEqual(self.get(path="/api/library/unrelated"), (404, {"error": "Not found."}))
        invalid_status, invalid = self.get("not-a-valid-library-cursor")
        self.assertEqual(invalid_status, 400)
        self.assertNotIn("code", invalid)
        other = self.studio.workspaces.create("Other pagination workspace")
        status, rows = self.get(workspace=other)
        self.assertEqual((status, rows["workspace_id"], rows["runs"], rows["next_before"]), (200, other, [], None))
        self.held_cursor(first["next_before"], workspace=other)
        self.page(expected[:30], next_before=expected[29])


if __name__ == "__main__":
    unittest.main()

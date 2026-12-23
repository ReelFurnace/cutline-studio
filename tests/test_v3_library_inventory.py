"""Hosted #99 metadata-only inventory witnesses; these do not render media."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import APIError
from cutline.v3.execution import COMPILER_VERSION, EXECUTION_SCHEMA, TrustedScope, canonical, digest_json
from cutline.v3.library_inventory import PAGE_SIZE, SCHEMA, read_library_inventory
from cutline.v3.store import V3Store

_OWNER = TrustedScope("owner", "default")
_TIED = 1_700_000_000


def _id(n):
    return f"00000000-0000-4000-8000-{n:012d}"


class V3LibraryInventory(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict("os.environ", {}, clear=True))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("Inventory is offline")))
        self.store = self.saved_store("first")
        self.enterContext(patch("cutline.v3.assets.AssetStore.path",
                                side_effect=AssertionError("Do not read an asset to list runs")))

    def saved_store(self, folder, *, v3=True):
        store = Store(self.home / folder)
        Studio(store, "offline-v3-library-inventory")
        if v3:
            V3Store(store, _OWNER)
        return store

    def seed(self, n, *, created=_TIED, state="review", cancel=False, compiler=COMPILER_VERSION,
             scope=_OWNER, store=None):
        """Registered metadata only, deliberately no graph completion or media."""
        store = store or self.store
        run_id = _id(n)
        doc = {"schema_version": EXECUTION_SCHEMA, "compiler_version": compiler,
               "scope": scope.to_dict(), "test_fixture": run_id}
        digest = digest_json(doc)
        revision = "execution_" + digest
        with store.tx() as cx:
            cx.execute("INSERT INTO v3_execution_revisions(id,digest,document) VALUES (?,?,?)",
                       (revision, digest, canonical({**doc, "revision_id": revision, "digest": digest})))
            cx.execute("INSERT INTO v3_runs(id,revision_id,request_id,request_digest,state,cancel_requested,created) "
                       "VALUES (?,?,?,?,?,?,?)",
                       (run_id, revision, "inventory:" + run_id, digest, state, int(cancel), created))
        return run_id

    def read(self, cursor=None, *, store=None, page_size=2, scope=_OWNER):
        return read_library_inventory(store or self.store, scope, cursor=cursor, page_size=page_size)

    def assert_page(self, result, expected):
        self.assertEqual(result["schema_version"], SCHEMA)
        self.assertEqual(result["scope"], _OWNER.to_dict())
        self.assertEqual([row["run_id"] for row in result["runs"]], expected)
        for row in result["runs"]:
            self.assertEqual(set(row), {"run_id", "execution_revision_id", "created", "state", "cancel_requested",
                                        "export_status", "selection_pin"})

    def assert_stale(self, cursor, *, store=None):
        with self.assertRaises(APIError) as ctx:
            self.read(cursor, store=store)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.public()["code"], "LIBRARY_V3_CURSOR_STALE")

    def test_stable_ties_and_snapshot_insertion_membership(self):
        # Deliberately nonmonotonic UUIDs to distinguish insertion from ID.
        members = [self.seed(n) for n in (50, 4, 17, 1, 38)]
        first = self.read()
        self.assert_page(first, members[::-1][:2])
        older = self.seed(98, created=_TIED - 20)
        tied_newer = self.seed(97)
        newer = self.seed(99, created=_TIED + 20)
        second = self.read(first["next_cursor"])
        third = self.read(second["next_cursor"])
        self.assert_page(second, members[::-1][2:4])
        self.assert_page(third, members[::-1][4:])
        self.assertIsNone(third["next_cursor"])
        fresh = self.read(page_size=PAGE_SIZE)
        self.assert_page(fresh, [newer, tied_newer, *members[::-1], older])

    def test_metadata_is_not_technical_readiness_and_private_rows_are_not_listed(self):
        current = self.seed(10)
        held = self.seed(11, state="hold")
        cancelled_review = self.seed(12, cancel=True)
        running = self.seed(13, state="running")
        self.seed(20, compiler="unsupported-fixture")
        self.seed(30, scope=TrustedScope("foreign", "default"))
        actual = self.read(page_size=10)
        self.assert_page(actual, [running, cancelled_review, held, current])
        self.assertEqual([row["export_status"] for row in actual["runs"]],
                         ["not_ready", "not_ready", "not_ready", "check_required"])

    def test_cursor_tamper_cross_database_expiry_and_lost_anchor_all_hold(self):
        for i in range(3):
            self.seed(i)
        first = self.read()
        cursor = first["next_cursor"]
        self.assertIsNotNone(cursor)
        copied = self.saved_store("second")
        for i in range(3):
            self.seed(i, store=copied)
        self.assert_stale(cursor, store=copied)
        self.assert_stale(cursor[:-1] + ("0" if cursor[-1] != "0" else "1"))
        self.assert_stale("not-a-cursor")
        with patch("cutline.v3.library_inventory.time.time", return_value=int(cursor.split(".")[2]) + 900):
            self.assert_stale(cursor)
        with self.store.tx() as cx:
            cx.execute("DELETE FROM v3_runs WHERE id=?", (first["runs"][1]["run_id"],))
        self.assert_stale(cursor)
        self.assert_page(self.read(), [_id(2), _id(0)])
        self.seed(3)
        first = self.read()
        with self.store.tx() as cx:
            cx.execute("DELETE FROM v3_runs WHERE id=?", (_id(3),))
        self.seed(4)  # May reuse the highest SQLite rowid; its identity differs.
        self.assert_stale(first["next_cursor"])

    def test_empty_and_cold_reads_do_not_bootstrap_the_graph(self):
        empty = self.read()
        self.assert_page(empty, [])
        self.assertIsNone(empty["next_cursor"])
        cold = self.saved_store("legacy", v3=False)
        with self.assertRaises(APIError) as ctx:
            self.read(store=cold)
        self.assertEqual(ctx.exception.public()["code"], "LIBRARY_V3_INVENTORY_HELD")
        with cold.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM sqlite_master WHERE name='v3_runs'").fetchone()[0], 0)
        for foreign in (TrustedScope("guest", "default"), TrustedScope("owner", "other")):
            with self.assertRaises(APIError) as ctx:
                self.read(scope=foreign)
            self.assertEqual(ctx.exception.status, 404)

    def test_page_size_is_bounded(self):
        for i in range(PAGE_SIZE + 1):
            self.seed(i)
        first = self.read(page_size=PAGE_SIZE)
        self.assertEqual(len(first["runs"]), PAGE_SIZE)
        self.assert_page(self.read(first["next_cursor"], page_size=PAGE_SIZE), [_id(0)])
        for limit in (True, 0, PAGE_SIZE + 1):
            with self.assertRaises(ValueError):
                self.read(page_size=limit)

"""Join #85 worker failures with #78's existing scoped reads, without settlement."""
import json
import os
import time
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.execution import TrustedScope
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.plan_admission import COMPARISON_FIXTURE
from cutline.v3.receipt_fixture import ReceiptFixtureAdmission
from cutline.v3.store import V3Store

import test_public_accounts as accounts
import test_v3_spending_read_walkthrough as spending
import test_v3_worker_provider_receipts as worker_cases


def durable_snapshot(graph):
    rows = spending.census(graph.legacy)
    with graph.tx(False) as cx:
        for table in ("v3_runs", "v3_nodes", "v3_assets"):
            rows[table] = [tuple(row) for row in cx.execute("SELECT * FROM " + table + " ORDER BY rowid")]
    return rows


class ReceiptOperatorReadTests(unittest.TestCase):
    def test_corrupt_worker_delivery_is_held_and_redacted_at_existing_scoped_reads(self):
        h = accounts.PublicAccountsTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.enterContext(patch.dict(os.environ, {"CUTLINE_V3_OFFLINE": "1",
            "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_PUBLIC_LIVE": "0"}))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("Operator evidence must not open sockets.")))
        h.studio = Studio(h.root, "no-public-password")
        alice, bob = h.login("receipt-operator-alice"), h.login("receipt-operator-bob")
        alice_scope, bob_scope = (h.settings(cookie)["workspace_scope"] for cookie in (alice, bob))
        a, b = (h.studio.accounts.member(cookie) for cookie in (alice, bob))

        def scoped(member, identity):
            trusted = TrustedScope(*identity.split("/", 1))
            return V3Store(h.studio.tenants.workspaces(member).store(trusted.workspace_id), trusted)

        graph = scoped(a, alice_scope)
        service = ReceiptFixtureAdmission(graph, COMPARISON_FIXTURE)
        revision = worker_cases.revision_for_receipt_fixture(graph)
        rid = graph.create(revision, request_id="scoped-corrupt-delivery")
        offer = service.preview(rid, run_cap_cents=500)
        service.reserve(offer, approved_digest=offer.fingerprint, approved_cents=offer.maximum_cents)
        broken = graph.root / "synthetic-invalid-container.mp4"
        # Fake Files metadata truthfully matches these bytes; the local video
        # probe, not a metadata mismatch, must stop the corrupt delivery.
        broken.write_bytes(b"not-an-mp4-container" * 12)
        now = time.time()
        offset = 0
        transport = worker_cases.FixtureTransport(graph.root, broken)
        fixture = service.worker(rid, transport=transport,
            credential_version=COMPARISON_FIXTURE.credential_version, clock=lambda: now + offset)
        workspace = WorkspaceWorker(h.studio, a, graph.scope.workspace_id, graph.legacy, receipt_fixture=fixture)
        self.assertTrue(workspace.tick())  # synthetic POST, original receipt
        offset = 10
        with patch("cutline.v3.store.time.time", return_value=now + offset):
            workspace.tick()  # same ID/Files/bytes, invalid container
        offset = 20
        with patch("cutline.v3.store.time.time", return_value=now + offset):
            workspace.tick()  # publish the safe held reason without another GET
        original = fixture.journal.public(fixture.aid)
        self.assertEqual((original["error_code"], original["asset_revision_id"]), ("VIDEO_CONTAINER", None))
        self.assertTrue(original["has_receipt"])
        self.assertEqual((original["dispatch_count"], original["download_count"]), (1, 1))
        calls = worker_cases.WorkspaceReceiptTests.calls(graph.root)
        self.assertEqual([call["method"] for call in calls], ["POST", "GET", "GET", "GET"])
        before = durable_snapshot(graph)
        with graph.tx(False) as cx:
            before_assets = cx.execute("SELECT count(*) FROM v3_assets WHERE kind='video'").fetchone()[0]
        self.assertEqual(before_assets, 0)

        spending_path, run_path = "/api/v3/spending", f"/api/v3/runs/{rid}"
        last = None
        for index in range(3):
            if index == 2:
                h.root = Store(h.root.root, require_existing=True)
                h.studio = Studio(h.root, "no-public-password")
            code, headers, ledger = h.call(spending_path, cookie=alice, scope=alice_scope)
            self.assertEqual(code, 200)
            self.assertEqual(dict(headers)["X-Cutline-Review-Scope"], alice_scope)
            self.assertEqual(dict(headers)["Cache-Control"], "private, no-store")
            item, = ledger["attempts"]
            self.assertEqual(set(item), spending.PUBLIC_ROW)
            self.assertEqual((item["state"], item["disposition"], item["ceiling"]),
                             ("accepted", "reserved", offer.maximum_cents))
            self.assertEqual((item["version"], item["authorized_cents"]), (0, offer.maximum_cents))
            self.assertIsNone(item["billing_at"])
            code, _, run = h.call(run_path, cookie=alice, scope=alice_scope)
            self.assertEqual(code, 200)
            self.assertIn("PROVIDER_READ_NEEDS_REVIEW", run["public_error"])
            self.assertFalse(run["actions"]["resume"])
            self.assertFalse(run["exports"])
            wire = json.dumps([ledger, run])
            for private in (worker_cases.RECEIPT, worker_cases.FILE, COMPARISON_FIXTURE.credential_version,
                            original["request_digest"], "worker_receipt", "receipt_digest", "asset_saved"):
                self.assertNotIn(private, wire)
            if last is not None:
                self.assertEqual([ledger, run], last)
            last = [ledger, run]
            self.assertEqual(durable_snapshot(scoped(a, alice_scope)), before)
        code, _, unreadable = h.call(run_path, cookie=bob, scope=bob_scope)
        self.assertEqual(code, 404)
        self.assertNotIn(rid, json.dumps(unreadable))
        self.assertEqual(h.call(spending_path, cookie=bob, scope=bob_scope)[2],
                         {"api_version": API_VERSION, "attempts": []})
        self.assertEqual(h.call(spending_path, cookie=bob, scope=alice_scope)[0], 409)
        self.assertEqual(h.call(spending_path, scope=alice_scope)[0], 401)
        self.assertEqual(durable_snapshot(scoped(a, alice_scope)), before)
        self.assertEqual(worker_cases.WorkspaceReceiptTests.calls(graph.root), calls)

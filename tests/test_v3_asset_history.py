"""Application invariants for asset collision fencing and opt-in upgrades."""
import fcntl
import hashlib
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.v3 import asset_history
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, compile_execution
from cutline.v3.registry import offline_profiles
from cutline.v3.store import V3Store, _DDL, _GRAPH_GUARDS


class MigrationInterrupted(BaseException):
    pass


class AssetHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.scope = TrustedScope("owner", "default")
        self.legacy = Store(self.root / "studio")
        self.store = V3Store(self.legacy, self.scope)
        self.assets = AssetStore(self.store)
        self.source = self.root / "source.json"
        self.source.write_text('{"schema_version":"fixture.asset-history.v1"}')

    def ingest(self, asset_id="fixture_input", **kwargs):
        return self.assets.ingest(self.source, asset_id=asset_id, kind="json",
            metadata={"schema_version": "fixture.asset-history.v1"}, provenance="owned_import", **kwargs)

    def make_run(self):
        payload = (Path(__file__).parent / "fixtures/v3_manifest/2_shots.json").read_text()
        result = compile_execution(payload, capabilities=offline_profiles(), scope=self.scope)
        self.assertTrue(result.valid)
        return self.store.create(result.revision, request_id="asset-history-fixture")

    def predecessor(self):
        """Construct the previously published schema in a disposable fixture."""
        with self.legacy.tx() as cx:
            cx.execute("DROP TRIGGER " + asset_history.GUARD_NAME)

    def snapshot(self):
        with self.legacy.tx(False) as cx:
            rows = {table: [tuple(row) for row in cx.execute("SELECT rowid,* FROM " + table + " ORDER BY rowid")]
                    for table in asset_history.GRAPH_TABLES}
            schema = [tuple(row) for row in cx.execute(
                "SELECT name,type,sql FROM sqlite_master WHERE name GLOB 'v3_*' ORDER BY name")]
        files = {str(path.relative_to(self.assets.directory)): hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in self.assets.directory.iterdir() if path.is_file()}
        return rows, schema, files

    def test_upgrade_refuses_unresolved_attempts_in_isolation_without_changing_any_row(self):
        # A previous *genuine* graph digest must never authorize new DDL
        # once an operation has appeared. Give each refusal its own store so
        # one earlier hold cannot hide a missing check for a different class.
        from dataclasses import replace
        import time
        from cutline.legacy_polling import RecoveryCursor
        from cutline.provider_settings import save_settings
        from cutline.v3.costing import BudgetLedger
        from cutline.v3.provider_adapters import MODEL, ProviderJournal, PollPolicy, prepare_omni_request
        from tools.v3_restore_inventory import _rows, _schema
        from tools.v3_restore_rehearsal import FIXTURE_KEY, offline_environment
        from test_v3_costing import quote
        from test_v3_provider_adapters import identity, SPEC
        network = self.enterContext(offline_environment())
        for kind, states in (("legacy", ("dispatching", "accepted", "uncertain")),
                             ("v3", ("prepared", "dispatching", "accepted", "uncertain", "settled_receipt"))):
            for state in states:
                with self.subTest(kind=kind, state=state):
                    legacy = Store(self.root / (kind + "-" + state), allow_legacy_key=False)
                    graph = V3Store(legacy, self.scope)
                    reviewed = asset_history.inspect_offline(legacy, self.scope)["inventory_sha256"]
                    with legacy.tx() as cx:
                        save_settings(cx, {"enabled": True, "key": FIXTURE_KEY})
                        version = cx.execute("SELECT id FROM cutline_provider_versions").fetchone()[0]
                    if kind == "legacy":
                        rid = legacy.create("Unresolved fixture", "Kore", "live", 550, pin_provider=True)
                        with legacy.tx() as cx:
                            cx.execute("UPDATE runs SET state='running' WHERE id=?", (rid,))
                        legacy.step(rid, "shot 1", 11, "gemini", 10)
                        legacy.dispatch(rid, "shot 1")
                        if state == "accepted":
                            RecoveryCursor(legacy).accept(rid, "shot 1", "saved-legacy", {"status": "in_progress"})
                        if state == "uncertain":
                            legacy.transition(rid, "shot 1", "uncertain", reason="Unknown outcome")
                        legacy.hold(rid, "Preserve original exposure")
                    else:
                        ledger = BudgetLedger(legacy, "owner/default")
                        request = prepare_omni_request(SPEC, identity=identity(credential_version=version))
                        price = replace(quote(run="run-1", amount=100000), request_digest=request.digest)
                        ledger.reserve(price, attempt_id="attempt-1", approved_cents=10, run_cap_cents=100,
                                       credential_version=version, provider_model=MODEL)
                        journal = ProviderJournal(graph, ledger)
                        journal.prepare(request)
                        if state != "prepared":
                            self.assertTrue(ledger.mark_dispatching("attempt-1"))
                            journal.dispatching("attempt-1", time.time(), PollPolicy())
                        if state in ("accepted", "settled_receipt"):
                            journal.acknowledge("attempt-1", "saved-receipt", "1" * 64)
                        if state == "uncertain":
                            journal.problem("attempt-1", "UNKNOWN_OUTCOME", uncertain=True)
                        if state == "settled_receipt":
                            # A settled charge alone still leaves an accepted read.
                            ledger.reconcile("attempt-1", evidence_id="fixture-charge", kind="confirmed_charge",
                                             amount_cents=10, actor="fixture", reason="Fixture settlement only",
                                             evidence_ref="fixture:charge", billing_at=int(time.time()),
                                             expected_version=ledger.inspect("attempt-1")["version"])
                            self.assertEqual(ledger.inspect("attempt-1")["state"], "settled")
                        self.assertEqual(journal.public("attempt-1")["phase"],
                                         "accepted" if state == "settled_receipt" else state)
                    with legacy.tx() as cx:
                        cx.execute("DROP TRIGGER " + asset_history.GUARD_NAME)
                        self.assertEqual(cx.execute("SELECT sum(ceiling) FROM all_exposure").fetchone()[0], 10)
                        snapshot = _schema(cx), _rows(cx)
                    for _ in range(2):
                        with self.assertRaisesRegex(Conflict, "asset-history contract"):
                            asset_history.inspect_offline(legacy, self.scope)
                        with self.assertRaisesRegex(Conflict, "asset-history contract"):
                            asset_history.upgrade_offline(legacy, self.scope, expected_inventory_sha256=reviewed)
                        with legacy.tx(False) as cx:
                            self.assertEqual((_schema(cx), _rows(cx)), snapshot)
        network.assert_not_called()

    def test_fresh_and_reopened_graph_install_and_validate_the_same_guard(self):
        saved = self.ingest()
        before = self.snapshot()
        reopened = V3Store(self.legacy, self.scope)
        self.assertEqual(AssetStore(reopened).get(saved.revision_id), saved)
        self.assertEqual(self.snapshot(), before)
        with self.store.tx(False) as cx:
            asset_history.validate(cx)
            self.assertEqual(cx.execute("PRAGMA recursive_triggers").fetchone()[0], 0)

    def test_unscoped_base_store_cannot_bypass_the_asset_transaction_fence(self):
        before = self.snapshot()
        with self.assertRaisesRegex(Conflict, "trusted scoped execution store"):
            AssetStore(self.legacy)
        self.assertEqual(self.snapshot(), before)

    def test_published_older_constructor_statements_preserve_the_added_guard(self):
        self.ingest()
        before = self.snapshot()
        # These statements are unchanged from the pre-guard constructor: they
        # create absent known objects, never drop unrecognized retained guards.
        with self.legacy.tx() as cx:
            for statement in _DDL:
                cx.execute(statement)
            cx.execute("INSERT OR IGNORE INTO v3_workspace VALUES (1,?,?,1)",
                       (self.scope.account_id, self.scope.workspace_id))
            for statement in _GRAPH_GUARDS:
                cx.execute(statement)
            asset_history.validate(cx)
        self.assertEqual(self.snapshot(), before)

    def test_colliding_asset_inserts_are_refused_for_every_identity_key(self):
        run = self.make_run()
        claim = self.store.claim_next(run)
        saved = self.ingest(producer_node_id=claim.node_id, producer_attempt_id=claim.attempt_id)
        with self.legacy.tx(False) as cx:
            row = dict(cx.execute("SELECT rowid AS physical_rowid,* FROM v3_assets WHERE revision_id=?",
                                  (saved.revision_id,)).fetchone())
        base = {key: value for key, value in row.items() if key != "physical_rowid"}
        fresh = {**base, "revision_id": "asset_" + "f" * 32,
                 "relative_path": "v3/assets/asset_" + "f" * 32 + ".json", "producer_attempt_id": None}
        candidates = {
            "revision": dict(base),
            "relative_path": {**fresh, "relative_path": base["relative_path"]},
            "producer_attempt": {**fresh, "producer_attempt_id": claim.attempt_id},
            **{alias: {**fresh, alias: row["physical_rowid"]} for alias in ("rowid", "_rowid_", "oid")},
        }
        before = self.snapshot()
        for name, candidate in candidates.items():
            for verb in ("INSERT OR REPLACE", "REPLACE"):
                with self.subTest(key=name, verb=verb), self.legacy.tx() as cx:
                    with self.assertRaisesRegex(sqlite3.IntegrityError, "V3 asset history cannot be replaced"):
                        cx.execute(verb + " INTO v3_assets (" + ",".join(candidate) + ") VALUES (" +
                                   ",".join("?" for _ in candidate) + ")", tuple(candidate.values()))
                self.assertEqual(self.snapshot(), before)
        # Idempotent ingestion retrieves its first revision before any INSERT.
        self.assertEqual(self.ingest(producer_node_id=claim.node_id, producer_attempt_id=claim.attempt_id), saved)
        self.assertEqual(self.snapshot(), before)
        self.assertNotEqual(self.ingest(asset_id="another_input").revision_id, saved.revision_id)

    def test_missing_guard_holds_constructor_and_retained_asset_access_before_file_reads(self):
        saved = self.ingest()
        path = self.assets.path(saved)
        self.predecessor()
        before = self.snapshot()
        original_open = os.open
        def reject_artifact_read(pathname, *args, **kwargs):
            if Path(pathname) in (path, self.source):
                raise AssertionError("A schema hold must precede artifact access")
            return original_open(pathname, *args, **kwargs)
        with patch("cutline.v3.assets.os.open", side_effect=reject_artifact_read):
            for function in (lambda: V3Store(self.legacy, self.scope), lambda: AssetStore(self.store),
                             lambda: self.assets.get(saved.revision_id), lambda: self.assets.path(saved), self.ingest):
                with self.subTest(operation=function), self.assertRaisesRegex(Conflict, "asset-history contract"):
                    function()
        self.assertEqual(self.snapshot(), before)

    def test_altered_guard_is_held_without_repair(self):
        self.ingest()
        self.predecessor()
        with self.legacy.tx() as cx:
            cx.execute("CREATE TRIGGER " + asset_history.GUARD_NAME + " BEFORE INSERT ON v3_assets BEGIN SELECT 1; END")
        before = self.snapshot()
        with self.assertRaises(Conflict):
            V3Store(self.legacy, self.scope)
        with self.assertRaises(Conflict):
            asset_history.inspect_offline(self.legacy, self.scope)
        self.assertEqual(self.snapshot(), before)

    def test_partial_graph_is_never_filled_in_by_constructor(self):
        legacy = Store(self.root / "partial")
        with legacy.tx() as cx:
            cx.execute(_DDL[0])
        with legacy.tx(False) as cx:
            before = [tuple(row) for row in cx.execute("SELECT name,type,sql FROM sqlite_master ORDER BY name")]
        with self.assertRaises(Conflict):
            V3Store(legacy, self.scope)
        with legacy.tx(False) as cx:
            self.assertEqual([tuple(row) for row in cx.execute("SELECT name,type,sql FROM sqlite_master ORDER BY name")], before)

    def test_explicit_upgrade_is_one_additive_trigger_with_unchanged_history_and_idempotent_replay(self):
        first = self.ingest()
        self.ingest(asset_id="another_input")
        self.predecessor()
        before = self.snapshot()
        inventory = asset_history.inspect_offline(self.legacy, self.scope)
        self.assertFalse(inventory["contract_installed"])
        self.assertEqual(inventory["asset_count"], 2)
        with self.assertRaises(Conflict):
            asset_history.upgrade_offline(self.legacy, self.scope, expected_inventory_sha256="0" * 64)
        self.assertEqual(self.snapshot(), before)
        result = asset_history.upgrade_offline(self.legacy, self.scope,
            expected_inventory_sha256=inventory["inventory_sha256"])
        self.assertTrue(result["contract_installed"])
        self.assertFalse(result["replayed"])
        self.assertEqual(result["inventory_sha256"], inventory["inventory_sha256"])
        after = self.snapshot()
        self.assertEqual((after[0], after[2]), (before[0], before[2]))
        self.assertEqual({item[0] for item in after[1]} - {item[0] for item in before[1]}, {asset_history.GUARD_NAME})
        self.assertEqual(AssetStore(V3Store(self.legacy, self.scope)).get(first.revision_id), first)
        self.assertTrue(asset_history.upgrade_offline(self.legacy, self.scope,
            expected_inventory_sha256=inventory["inventory_sha256"])["replayed"])
        self.assertEqual(self.snapshot(), after)

    def test_changed_inventory_or_wrong_scope_does_not_authorize_upgrade(self):
        run = self.make_run()
        self.store.cancel(run)
        self.ingest()
        self.predecessor()
        inventory = asset_history.inspect_offline(self.legacy, self.scope)
        with self.legacy.tx() as cx:
            cx.execute("INSERT INTO v3_events(run_id,kind,detail) VALUES (?,'note','New retained offline evidence')", (run,))
        before = self.snapshot()
        with self.assertRaises(Conflict):
            asset_history.upgrade_offline(self.legacy, self.scope, expected_inventory_sha256=inventory["inventory_sha256"])
        with self.assertRaises(Conflict):
            asset_history.inspect_offline(self.legacy, TrustedScope("different_owner", "default"))
        self.assertEqual(self.snapshot(), before)

    def test_busy_queue_and_active_worker_lock_hold_preflight(self):
        run = self.make_run()
        with self.assertRaises(Conflict):
            asset_history.inspect_offline(self.legacy, self.scope)
        self.store.cancel(run)
        path = self.legacy.root / "v3-worker.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(Conflict):
                asset_history.inspect_offline(self.legacy, self.scope)
        finally:
            os.close(fd)

    def test_unrecognized_predecessor_and_changed_media_preserve_every_record(self):
        saved = self.ingest()
        path = self.assets.path(saved)
        self.predecessor()
        path.write_bytes(b"x" * saved.size_bytes)
        before = self.snapshot()
        with self.assertRaises(Conflict):
            asset_history.inspect_offline(self.legacy, self.scope)
        self.assertEqual(self.snapshot(), before)
        with self.legacy.tx() as cx:
            cx.execute("DROP TRIGGER v3_assets_no_delete")
        before = self.snapshot()
        with self.assertRaises(Conflict):
            asset_history.upgrade_offline(self.legacy, self.scope, expected_inventory_sha256="0" * 64)
        self.assertEqual(self.snapshot(), before)

    def test_interruption_after_guard_creation_rolls_back_and_explicit_retry_preserves_rows(self):
        self.ingest()
        self.predecessor()
        inventory = asset_history.inspect_offline(self.legacy, self.scope)
        before = self.snapshot()
        with patch("cutline.v3.asset_history.validate", side_effect=MigrationInterrupted):
            with self.assertRaises(MigrationInterrupted):
                asset_history.upgrade_offline(self.legacy, self.scope,
                    expected_inventory_sha256=inventory["inventory_sha256"])
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(asset_history.upgrade_offline(self.legacy, self.scope,
            expected_inventory_sha256=inventory["inventory_sha256"])["replayed"])


if __name__ == "__main__":
    unittest.main()

"""Offline rollout boundaries against real disposable legacy and V3 stores."""
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline import budget_contract
from cutline.db import Store
from cutline.v3.costing import BudgetLedger
import test_budget_contract
import test_release_deploy as release
import test_v3_runtime
import test_v3_provider_adapters as provider
from test_v3_costing import quote, reserve

app = release.app


class ReleaseBudgetContractTests(unittest.TestCase):
    def runtime(self):
        case = test_v3_runtime.RuntimeTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_account_budget_protocol_is_not_writer_contract_authority(self):
        argv = ["deploy-cutline", app.ACCOUNT_BUDGET_PROTOCOL, release.SHA, release.DIGEST, "actor"]
        with patch.object(app.sys, "argv", argv), patch.object(app.sys, "stdin", None), \
                patch.object(app, "deploy") as deploy:
            with self.assertRaisesRegex(RuntimeError, "budget-contract-v1 protocol"):
                app.main()
        deploy.assert_not_called()

    def test_activated_host_refuses_account_only_predecessor_before_registry_io(self):
        with TemporaryDirectory() as temp:
            config = Path(temp)
            for name in (app.ACCOUNT_BUDGET_MARKER, app.BUDGET_CONTRACT_MARKER):
                (config / name).write_text("1\n")
            with patch.object(app, "CONFIG", config), patch.object(app, "runtime_config", return_value=release.FLAGS), \
                    patch.object(app.os, "geteuid", return_value=0), \
                    patch.object(app, "protected", side_effect=lambda p: p), \
                    patch.object(app, "output", side_effect=[release.OLD, "same-id", "same-id"]), \
                    patch.object(app, "image_label", side_effect=["1", "1", ""]), \
                    patch.object(app, "assert_gate_mounted"), patch.object(app, "invoke") as invoke, \
                    patch.object(app, "switch") as switch:
                with self.assertRaisesRegex(RuntimeError, "forward repair"):
                    app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
            invoke.assert_not_called()
            switch.assert_not_called()

    def test_account_only_incoming_digest_is_rejected_before_switch(self):
        with TemporaryDirectory() as temp:
            with patch.object(app, "CONFIG", Path(temp)), patch.object(app, "runtime_config", return_value=release.FLAGS), \
                    patch.object(app.os, "geteuid", return_value=0), patch.object(app, "protected"), \
                    patch.object(app, "output", side_effect=[release.OLD, "same-id", "same-id", release.SHA, "/disposable"]), \
                    patch.object(app, "image_label", side_effect=["1", "1", "1", "1", "1", ""]), \
                    patch.object(app, "assert_gate_mounted"), patch.object(app, "invoke"), \
                    patch.object(app, "exclusive_admission") as gate, patch.object(app, "switch") as switch:
                with self.assertRaisesRegex(RuntimeError, "writer contract; refusing downgrade"):
                    app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
            gate.assert_not_called()
            switch.assert_not_called()

    def test_process_interruption_leaves_capable_paused_override_and_epoch(self):
        class Crash(BaseException):
            pass
        with TemporaryDirectory() as temp:
            config = Path(temp)
            seen = []
            def command(override, *args):
                image = json.loads(override.read_text())["services"]["studio"]["image"]
                seen.append((image, args[0]))
                if args[0] == "up":
                    raise Crash()
                return ("disposable-compose",)
            with patch.object(app, "CONFIG", config), patch.object(app, "compose", side_effect=command), \
                    patch.object(app, "invoke"), patch.object(app, "verify") as verify:
                with self.assertRaises(Crash):
                    app.switch(release.NEW, release.OLD, release.FLAGS,
                        prior_budget_compatible=True, budget_activated=False,
                        prior_contract_compatible=False, contract_activated=False)
            self.assertEqual((config / app.BUDGET_CONTRACT_MARKER).read_text(), "1\n")
            saved = json.loads((config / "current.image.json").read_text())["services"]["studio"]
            self.assertEqual(saved["image"], release.NEW)
            self.assertEqual({k: saved["environment"][k] for k in app.PAID_OFF}, app.PAID_OFF)
            self.assertEqual([action for _, action in seen if action != "config"], ["stop", "up"])
            self.assertNotIn((release.OLD, "up"), seen)
            verify.assert_not_called()

    def test_corrupt_host_epoch_is_not_treated_as_first_installation(self):
        with TemporaryDirectory() as temp, patch.object(app, "CONFIG", Path(temp)), \
                patch.object(app, "protected", side_effect=lambda p: p):
            marker = Path(temp) / app.BUDGET_CONTRACT_MARKER
            self.assertFalse(app.budget_contract_activated())
            for content in ("", "2\n", "1\nignored"):
                marker.write_text(content)
                with self.assertRaisesRegex(RuntimeError, "Invalid spending writer"):
                    app.budget_contract_activated()
            marker.write_text("1\n")
            self.assertTrue(app.budget_contract_activated())

    def test_held_legacy_receipt_and_unknown_purchase_are_not_idle(self):
        for state in ("accepted", "dispatching", "uncertain"):
            with self.subTest(state=state), TemporaryDirectory() as temp:
                store = Store(temp)
                rid = test_budget_contract.ready(store)
                store.dispatch(rid, "fixture")
                if state != "dispatching":
                    store.transition(rid, "fixture", state, receipt="retained-operation" if state == "accepted" else None)
                store.hold(rid, "Disposable held operation")
                with self.assertRaisesRegex(RuntimeError, "unresolved"):
                    app.assert_idle(store.root)

    def test_real_v3_queued_run_and_held_accepted_node_block_replacement(self):
        case = self.runtime()
        rid = case.create()
        with self.assertRaisesRegex(RuntimeError, "V3 run is queued or running"):
            app.assert_idle(case.legacy.root)
        claim = case.store.claim_next(rid)
        case.store.record_fixture_dispatch(claim)
        case.store.accept_fixture(claim, "synthetic_retained_receipt")
        self.assertEqual(case.store.get_run(rid)["state"], "hold")
        with self.assertRaisesRegex(RuntimeError, "operation or receipt remains unresolved"):
            app.assert_idle(case.legacy.root)

    def test_orphaned_attempt_receipt_cannot_hide_behind_a_terminal_node(self):
        case = self.runtime()
        rid = case.create()
        claim = case.store.claim_next(rid)
        case.store.record_fixture_dispatch(claim)
        case.store.accept_fixture(claim, "synthetic_retained_receipt")
        with case.store.tx() as cx:
            cx.execute("UPDATE v3_nodes SET state='failed' WHERE run_id=?", (rid,))
            cx.execute("UPDATE v3_attempts SET state='failed' WHERE id=?", (claim.attempt_id,))
        with self.assertRaisesRegex(RuntimeError, "retained V3 receipt"):
            app.assert_idle(case.legacy.root)

    def test_graph_unknown_version_partial_schema_and_unknown_state_are_held(self):
        for damage in ("version", "missing", "unknown_table", "state"):
            with self.subTest(damage=damage):
                case = self.runtime()
                if damage == "state":
                    case.create()
                with case.store.tx() as cx:
                    if damage == "version":
                        cx.execute("PRAGMA ignore_check_constraints=ON")
                        cx.execute("DROP TRIGGER v3_workspace_no_update")
                        cx.execute("UPDATE v3_workspace SET schema_version=999")
                    elif damage == "missing":
                        cx.execute("DROP TABLE v3_attempts")
                    elif damage == "unknown_table":
                        cx.execute("CREATE TABLE v3_future_queue(state TEXT)")
                    else:
                        cx.execute("PRAGMA ignore_check_constraints=ON")
                        cx.execute("UPDATE v3_runs SET state='future'")
                with self.assertRaisesRegex((RuntimeError, sqlite3.Error), "Unknown|Incomplete"):
                    app.assert_idle(case.legacy.root)

    def test_spend_unknown_or_accepted_without_graph_is_not_idle(self):
        for state in ("dispatching", "accepted", "uncertain"):
            with self.subTest(state=state), TemporaryDirectory() as temp:
                store = Store(temp)
                ledger = BudgetLedger(store, "owner/default")
                reserve(ledger, quote())
                ledger.mark_dispatching("attempt-1")
                if state != "dispatching":
                    ledger.record_outcome("attempt-1", state=state,
                        receipt_ref="retained-receipt" if state == "accepted" else None)
                with self.assertRaisesRegex(RuntimeError, "unknown purchase is unresolved"):
                    app.assert_idle(store.root)

    def test_provider_journal_receipt_is_checked_even_if_money_was_marked_settled(self):
        case = provider.AdapterJournalTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        adapter = case.adapter(provider.response(provider.document()))
        adapter.submit("attempt-1")
        with case.store.tx() as cx:
            cx.execute("UPDATE v3_spend_reservations SET state='settled',disposition='exposure'")
        with self.assertRaisesRegex(RuntimeError, "retained V3 provider operation"):
            app.assert_idle(case.store.legacy.root)
        self.assertEqual(len(case.transport.calls), 1)  # A synthetic in-process fixture only.

    def test_terminal_graph_is_idle_and_precontract_restore_is_not(self):
        case = self.runtime()
        rid = case.create()
        case.worker().run_until_idle(rid)
        self.assertEqual(case.store.get_run(rid)["state"], "review")
        app.assert_idle(case.legacy.root, require_contract=True)
        with TemporaryDirectory() as temp:
            old = test_budget_contract.legacy_db.Store(temp)
            app.assert_idle(old.root)
            with self.assertRaisesRegex(RuntimeError, "writer contract is unavailable"):
                app.assert_idle(old.root, require_contract=True)
        (case.legacy.root / budget_contract.MARKER).unlink()
        with self.assertRaisesRegex(RuntimeError, "writer contract is unavailable"):
            app.assert_idle(case.legacy.root)


if __name__ == "__main__":
    unittest.main()

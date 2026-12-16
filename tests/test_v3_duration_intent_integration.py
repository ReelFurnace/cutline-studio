"""Non-shipping fixtures: scoped advisory read and old-reader activation counterexample."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cutline.admission import AuthorityUnavailable
from cutline.db import Conflict, Store
from cutline.v3 import asset_history
from cutline.v3.api import API_VERSION, V3API, read_json
from cutline.v3.duration_intent import DurationIntent
from cutline.v3.execution import ExecutionRevision, TrustedScope, canonical, digest_json
from cutline.v3.integration import capacity_snapshot
from cutline.v3.store import V3Store, _DDL, _GRAPH_GUARDS
from historical_v3_reader import predecessor_modules


def snapshot(store):
    with store.tx(False) as cx:
        return tuple(cx.iterdump())


def assess_saved(store, trusted_scope, plan_id, intent):
    """Test adapter, not an externally accessible API or a new queue reader."""
    with store.tx(False) as cx:
        cx.execute("PRAGMA query_only=ON")
        row = cx.execute("SELECT document,revision_digest FROM v3_api_plans WHERE id=? AND scope=?",
                         (plan_id, trusted_scope.account_id + "/" + trusted_scope.workspace_id)).fetchone()
        if row is None:
            raise ValueError("scoped plan unavailable")
        revision = ExecutionRevision.from_dict(read_json(row["document"].encode()))
        if revision.scope != trusted_scope or revision.digest != row["revision_digest"]:
            raise ValueError("unverified revision")
        # Never use a caller's length, a container duration, or that plan's preferred target.
        return intent.assess(revision.manifest["timeline"]["duration_frames"])


class IntentBoundary(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "original")
        self.scope = TrustedScope("owner", "default")
        self.api = V3API(self.store, self.scope, enabled=True)
        manifest = json.loads((Path(__file__).parent/"fixtures"/"v3_manifest"/"2_shots.json").read_text())
        manifest["duration_policy"].update(minimum_frames=600, target_frames=900, maximum_frames=1050)
        self.preview = self.api.preview({"api_version": API_VERSION, "mode": "offline", "manifest": manifest})

    def test_saved_plan_is_read_only_scoped_and_not_measured_or_admitted(self):
        before = snapshot(self.store)
        intent = DurationIntent(1830, 600)
        plan = self.preview["plan_id"]
        self.assertEqual(assess_saved(self.store, self.scope, plan, intent).shortfall_frames, 930)
        for scope in (TrustedScope("other", "default"), TrustedScope("owner", "elsewhere")):
            with self.assertRaisesRegex(ValueError, "scoped plan unavailable"):
                assess_saved(self.store, scope, plan, intent)
        self.assertEqual(snapshot(self.store), before)
        self.assertEqual(self.api.store.list_runs(), [])

    def test_mismatched_saved_digest_is_never_usable_as_floor_evidence(self):
        with self.store.tx() as cx:
            row = cx.execute("SELECT * FROM v3_api_plans WHERE id=?", (self.preview["plan_id"],)).fetchone()
            cx.execute("INSERT INTO v3_api_plans VALUES(?,?,?,?,?,?,?)", ("plan_"+"f"*32, row["scope"],
                       row["registry_revision"], "0"*64, row["document"], row["created"], row["expires"]))
        before = snapshot(self.store)
        with self.assertRaisesRegex(ValueError, "unverified revision"):
            assess_saved(self.store, self.scope, "plan_"+"f"*32, DurationIntent(1800, None))
        self.assertEqual(snapshot(self.store), before)

    def sealed_workspace(self, version, *, future_schema=True):
        # Build a separate disposable candidate authority from scratch. No existing
        # rows are migrated and no guard/trigger (old or new) is ever dropped.
        probe = Store(self.root/f"authority-{version}-{future_schema}")
        with self.store.tx(False) as cx:
            raw = cx.execute("SELECT document FROM v3_api_plans WHERE id=?", (self.preview["plan_id"],)).fetchone()[0]
        future = json.loads(raw)
        if future_schema:
            future["schema_version"] = "fixture.future.execution"
        excluded = {"revision_id", "digest", "provider_dispatch_authorized", "production_qualified"}
        digest = digest_json({k: v for k, v in future.items() if k not in excluded})
        future.update(revision_id="execution_"+digest, digest=digest)
        with probe.tx() as cx:
            for ddl in _DDL:
                cx.execute(ddl.replace("CHECK(schema_version=1)", f"CHECK(schema_version={version})"))
            cx.execute("INSERT INTO v3_workspace VALUES(1,'owner','default',?)", (version,))
            for ddl in _GRAPH_GUARDS:
                cx.execute(ddl)
            asset_history.install_fresh(cx)
            cx.execute("INSERT INTO v3_execution_revisions(id,digest,document) VALUES(?,?,?)",
                       (future["revision_id"], digest, canonical(future)))
            cx.execute("INSERT INTO v3_runs(id,revision_id,request_id,request_digest,state) VALUES(?,?,?,?,'queued')",
                       ("future-run", future["revision_id"], "fixture-request", digest))
            for ordinal, node in enumerate(future["nodes"]):
                cx.execute("INSERT INTO v3_nodes(run_id,node_id,ordinal,kind,state,request_digest,dependencies) "
                           "VALUES (?,?,?,?,'pending',?,?)", ("future-run", node["node_id"], ordinal, node["kind"],
                           digest_json(node), canonical(node["dependencies"])))
        return probe

    def test_old_reader_inside_legacy_workspace_can_write_a_hold_without_taking_a_node(self):
        probe = self.sealed_workspace(1)
        before = snapshot(probe)
        # Use exact archived code, not a mocked worker or an expectation that the
        # current reader must retain this undesirable behavior indefinitely.
        control = self.sealed_workspace(1, future_schema=False)
        with predecessor_modules(self) as (old_api, old_integration):
            scope = old_integration.TrustedScope("owner", "default")
            self.assertIsNotNone(old_api.V3Store(control, scope).claim_next())
            saved = old_api.V3Store(probe, old_integration.TrustedScope("owner", "default"))
            self.assertIsNone(saved.claim_next())
        self.assertNotEqual(snapshot(probe), before)
        with probe.tx(False) as cx:
            state, reason = cx.execute("SELECT state,public_error FROM v3_runs").fetchone()
            self.assertEqual(state, "hold")
            self.assertIn("EXECUTION_RECORD_INVALID", reason)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts").fetchone()[0], 0)

    def test_unknown_workspace_marker_rejected_before_claim_path_no_rows_changed(self):
        probe = self.sealed_workspace(2)
        before = snapshot(probe)
        with self.assertRaises(AuthorityUnavailable):
            capacity_snapshot(probe)
        with self.assertRaises(Conflict):
            V3Store(probe, self.scope)
        with predecessor_modules(self) as (old_api, old_integration):
            with self.assertRaises(AuthorityUnavailable):
                old_integration.capacity_snapshot(probe)
            with self.assertRaises(Conflict):
                old_api.V3Store(probe, old_integration.TrustedScope("owner", "default"))
        self.assertEqual(snapshot(probe), before)

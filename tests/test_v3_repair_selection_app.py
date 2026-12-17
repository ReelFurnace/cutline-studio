"""Hosted WSGI tests of the real offline selection boundary; no provider calls."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline.db import Conflict, Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.continuity import ContinuityError, ContinuityService, ReviewPrincipal
from cutline.v3.continuity_repair import ContinuityRepairService
from cutline.v3.execution import TrustedScope, digest_json
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.repair_quote_basis import RepairQuoteReader
from cutline.v3.repair_selection_journal import EMPTY_SELECTION_VERSION, RepairSelectionVersion
from cutline.v3.review_service import ReviewService
from cutline.v3.store import V3Store
from tools.v3_render_fixture import fixture_manifest
import test_v3_continuity as continuity_fixtures
import test_v3_continuity_repair as repair_fixtures
import test_v3_review_service as review_fixtures
import test_v3_routes as app_fixtures


class RepairSelectionAppTests(unittest.TestCase):
    call = app_fixtures.V3Routes.call
    bind = repair_fixtures.ContinuityRepairTests.bind
    capture = repair_fixtures.ContinuityRepairTests.capture
    assert_uncharged = repair_fixtures.ContinuityRepairTests.assert_uncharged

    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {"CUTLINE_V3_OFFLINE": "1",
            "CUTLINE_V3_REPAIR_SELECTION": "1"}, clear=True))
        self.no_socket = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        self.legacy = Store(Path(self.temp) / "studio")
        self.studio = Studio(self.legacy, "local-offline-fixture")
        self.auth = self.studio.credential
        self.scope = TrustedScope("owner", "default")
        self.store = V3Store(self.legacy, self.scope)
        self.assets = AssetStore(self.store)
        self.service = ContinuityService(self.store)
        self.repair = ContinuityRepairService(self.service)
        self.principal = ReviewPrincipal(self.scope, "test-offline-reviewer", "fixture-review-v1")
        self.bible = self.service.publish_bible("story_entities", continuity_fixtures.entity_records(),
                                               principal=self.principal)
        self.previous = self.bind(fixture_manifest(2), ())
        self.origin_path = f"/api/v3/continuity-bindings/{self.previous.asset.revision_id}/admit"
        self.origin_request = {"api_version": API_VERSION, "request_id": "offline-origin-test", "confirmed_offline": True}
        status, _, admitted = self.call(self.origin_path, data=self.origin_request)
        self.assertEqual(status, 201, admitted)
        self.assertFalse(admitted["provider_dispatch_authorized"])
        self.run_id = admitted["id"]
        worker = WorkspaceWorker(self.studio, None, "default", self.legacy)
        worker.v3.run_until_idle(self.run_id)
        self.assertEqual(self.store.get_run(self.run_id)["state"], "review")
        self.review = self.submit_review(self.run_id)
        self.path = f"/api/v3/runs/{self.run_id}/repair-selection"
        draft = fixture_manifest(2)
        draft["shots"][0]["prompt"] += " Change the framing."
        self.proposed = self.bind(draft, ())
        self.prepare_path = f"/api/v3/runs/{self.run_id}/repair-proposals"
        self.prepare_request = {"api_version": API_VERSION, "session_id": self.review["session_id"],
                                "proposed_binding": self.proposed.asset.revision_id}
        status, _, proposal = self.call(self.prepare_path, data=self.prepare_request)
        self.assertEqual(status, 201, proposal)
        self.assertFalse(proposal["provider_dispatch_authorized"])
        self.impact = SimpleNamespace(revision_id=proposal["repair_revision"])

    def submit_review(self, run_id):
        history = ReviewService(self.store)
        session = history.create_session(run_id, {"request_id": "offline-repair-review"})
        return history.submit(run_id, session["session_id"],
            review_fixtures.ReviewServiceTests.ratings(self, session))

    def selection(self, expected=None):
        return {"api_version": API_VERSION, "action": "select", "repair_revision": self.impact.revision_id,
                "session_id": self.review["session_id"], "expected_version": (
                    asdict(EMPTY_SELECTION_VERSION) if expected is None else expected)}

    def counts(self):
        with self.store.tx(False) as cx:
            names = cx.execute("SELECT name FROM sqlite_schema WHERE type='table' "
                               "AND name GLOB 'v3_repair_selection_*' ORDER BY name").fetchall()
            return {name: cx.execute("SELECT count(*) FROM " + name).fetchone()[0] for name, in names}

    def assert_selection(self, response, state, *, generation):
        status, headers, value = response
        self.assertEqual(status, 200, value)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(value["status"], state)
        self.assertEqual(value["version"]["generation"], generation)
        self.assertFalse(value["provider_dispatch_authorized"])
        self.assertFalse(value["quality_accepted"])
        self.assertEqual(value["current_creative_status"], "inconclusive")
        return value

    def test_workbench_authors_bound_origin_and_one_shot_edit_through_real_app(self):
        self.studio.v3_review_ui_enabled = True
        page = self.call("/reviews")
        self.assertIn(b'id="repair-workbench" class="panel" aria-labelledby="repair-title" hidden', page[2])
        capability = self.call("/api/v3/repair-workbench")
        self.assertEqual((capability[0], capability[2]["enabled"]), (200, True))
        self.assertFalse(capability[2]["provider_dispatch_authorized"])
        self.assertEqual(self.call("/api/v3/repair-workbench", headers={"HTTP_AUTHORIZATION": ""})[0], 401)
        with patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE": "1"}):
            self.assertEqual(self.call("/api/v3/repair-workbench")[0], 404)
        endpoint = "/api/v3/repair-workbench/bindings"
        body = {"api_version": API_VERSION, "manifest": fixture_manifest(2),
                "entities": continuity_fixtures.entity_records(), "confirmed_offline": True}
        for row in body["entities"]:
            row["reference_requirement"] = "optional"
        self.assertEqual(self.call(endpoint, data={**body, "credentials": "not-authorized"})[0], 400)
        not_local = {**body["manifest"], "assets": [{"id": "not-a-trusted-reference"}]}
        self.assertEqual(self.call(endpoint, data={**body, "manifest": not_local})[0], 400)
        self.assertEqual(self.call(endpoint, data={**body, "confirmed_offline": False})[0], 409)
        created = self.call(endpoint, data=body)
        self.assertEqual(created[0], 201, created)
        binding = created[2]["binding_revision"]
        recovered = self.call(endpoint, data=body)
        self.assertEqual((recovered[0], recovered[2]["binding_revision"]), (200, binding))
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0], 1)
        response = self.call(f"/api/v3/continuity-bindings/{binding}/admit", data={
            "api_version": API_VERSION, "request_id": "authored-workbench", "confirmed_offline": True})
        self.assertEqual(response[0], 201, response)
        run = response[2]["id"]
        WorkspaceWorker(self.studio, None, "default", self.legacy).v3.run_until_idle(run)
        prior = self.submit_review(run)
        detail = f"/api/v3/runs/{run}/repair-workbench"
        response = self.call(detail)
        self.assertEqual(response[0], 200, response)
        self.assertEqual([x["id"] for x in response[2]["shots"]], ["shot_0", "shot_1"])
        edit = {"api_version": API_VERSION, "session_id": prior["session_id"],
                "shot_id": "shot_1", "prompt": "A revised wide view of the local motion pattern."}
        self.assertEqual(self.call(detail, data={**edit, "old_binding": self.proposed.asset.revision_id})[0], 400)
        proposal = self.call(detail, data=edit)
        self.assertEqual(proposal[0], 201, proposal)
        self.assertEqual(proposal[2]["affected_shots"], ["shot_1"])
        self.assertEqual(proposal[2]["unchanged_shots"], ["shot_0"])
        self.assertEqual(self.call(detail, data=edit)[2]["repair_revision"], proposal[2]["repair_revision"])
        selection_url = f"/api/v3/runs/{run}/repair-selection"
        version = self.call(selection_url)[2]["version"]
        selected = self.assert_selection(self.call(selection_url, data={"api_version": API_VERSION,
            "action": "select", "repair_revision": proposal[2]["repair_revision"], "session_id": prior["session_id"],
            "expected_version": version}), "selected", generation=1)
        self.assertEqual(selected["impact"]["affected_shots"], ["shot_1"])
        self.assertEqual(ReviewService(self.store).session(run, prior["session_id"]), prior | {"replayed": False})
        self.assert_uncharged()

    def test_bound_admission_and_preparation_replay_exact_origin_only(self):
        replay = self.call(self.origin_path, data=self.origin_request)
        self.assertEqual(replay[0], 200, replay)
        self.assertEqual(replay[2]["id"], self.run_id)
        self.assertTrue(replay[2]["replayed"])
        # A separate saved binding of the same manifest may not reuse the
        # original submission or redirect the authoritative origin.
        same = self.bind(fixture_manifest(2), ())
        self.assertEqual(self.call(self.origin_path.replace(self.previous.asset.revision_id, same.asset.revision_id),
                                   data=self.origin_request)[0], 409)
        recovered = self.call(self.prepare_path, data=self.prepare_request)
        self.assertEqual(recovered[0], 200, recovered)
        self.assertEqual(recovered[2]["repair_revision"], self.impact.revision_id)
        self.assertTrue(recovered[2]["replayed"])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_events WHERE kind='continuity_repair_prepared_v1'").fetchone()[0], 1)
        self.assert_uncharged()

    def test_repair_quote_basis_exact_history_request_and_aba_hold(self):
        basis_url = self.path.removesuffix("repair-selection") + "repair-quote-basis"
        self.assertEqual(self.call(basis_url)[0], 409)
        self.assertEqual(self.call(basis_url, headers={"HTTP_AUTHORIZATION": ""})[0], 401)
        selected = self.assert_selection(self.call(self.path, data=self.selection()), "selected", generation=1)
        checked = self.call(basis_url)
        self.assertEqual(checked[0], 200, checked[2])
        self.assertEqual(checked[1]["Cache-Control"], "private, no-store")
        value = checked[2]
        self.assertIsNone(value["maximum_provider_cost_cents"])
        self.assertFalse(value["is_paid_quote"])
        self.assertFalse(value["consent_available"])
        self.assertFalse(value["provider_dispatch_authorized"])
        self.assertEqual(self.call(basis_url, data={"api_version": API_VERSION, "confirmed": True})[0], 404)
        report = self.repair.read_impact(self.impact.revision_id)
        self.assertEqual(value["graph_digest"], digest_json({"before": report["before"], "after": report["after"]}))
        self.assertEqual(value["selection_version"], selected["version"])
        self.assertEqual([item["shot_id"] for item in value["replacement_candidates"]], ["shot_0"])
        replacement = value["replacement_candidates"][0]
        self.assertEqual(replacement["effective_request_sha256"], report["after"]["shot_0"]["request_digest"])
        capability = replacement["capability"]
        _, saved = self.service._load(report["proposed_binding"]["revision_id"], "binding")
        self.assertEqual(saved["capabilities"][capability["id"]],
                         {"revision": capability["revision"], "sha256": capability["sha256"]})
        self.assertEqual(capability["provider"], "fixture")
        self.assertEqual(capability["model"], "moving-test-pattern")
        old = {item["shot_id"]: item for item in value["historical_sources"]}
        for shot in ("shot_0", "shot_1"):
            self.assertEqual(old[shot]["asset"]["revision_id"], self.store.artifact_for_run(self.run_id, shot))
            self.assertIsNone(old[shot]["receipt_sha256"])
        self.assertEqual(old["shot_0"]["status"], "reassess")
        self.assertEqual(old["shot_1"]["status"], "preserve")
        reopened_store = V3Store(Store(self.legacy.root, require_existing=True), self.scope, initialize=False)
        reader = RepairQuoteReader(reopened_store)
        version = RepairSelectionVersion(**selected["version"])
        basis = reader.recheck(self.run_id, expected_selection=version, expected_basis_sha256=value["basis_sha256"])
        self.assertEqual(basis.digest, value["basis_sha256"])
        with self.assertRaises(ContinuityError) as stale:
            reader.recheck(self.run_id, expected_selection=version, expected_basis_sha256="0" * 64)
        self.assertEqual(stale.exception.code, "REPAIR_QUOTE_BASIS_STALE")
        source = self.assets.path(self.assets.get(old["shot_1"]["asset"]["revision_id"]), verify=True)
        original = source.read_bytes()
        try:
            source.write_bytes(b"Hosted fixture changes one preserved asset.")
            self.assertEqual(self.call(basis_url)[0], 409)
        finally:
            source.write_bytes(original)
        self.assertEqual(self.call(basis_url)[2]["basis_sha256"], value["basis_sha256"])
        cleared = self.assert_selection(self.call(self.path, data={"api_version": API_VERSION, "action": "clear",
            "expected_version": selected["version"]}), "cleared", generation=2)
        self.assertEqual(self.call(basis_url)[0], 409)
        self.assert_selection(self.call(self.path, data=self.selection(cleared["version"])), "selected", generation=3)
        self.assertNotEqual(self.call(basis_url)[2]["basis_sha256"], value["basis_sha256"])
        with self.assertRaises(ContinuityError) as stale:
            reader.recheck(self.run_id, expected_selection=version, expected_basis_sha256=value["basis_sha256"])
        self.assertEqual(stale.exception.code, "REPAIR_QUOTE_BASIS_STALE")
        self.assert_uncharged()

    def test_unwired_synthetic_consumer_reuses_only_exact_graph_and_terms(self):
        from tools.synthetic_repair_quote_receipt import (
            ACKNOWLEDGEMENT, FixtureConsent, SyntheticRepairQuoteConsumer,
        )
        selected = self.assert_selection(self.call(self.path, data=self.selection()), "selected", generation=1)
        reader = SyntheticRepairQuoteConsumer(self.store)
        counts = self.counts()
        receipt = reader.issue(self.run_id, now=10)
        self.assertEqual([item.shot_id for item in receipt.replacements], ["shot_0"])
        self.assertFalse(receipt.is_paid_quote)
        route = self.path.removesuffix("repair-selection") + "repair-quote-basis"
        basis = self.call(route)[2]
        self.assertEqual(receipt.basis_sha256, basis["basis_sha256"])
        self.assertEqual(receipt.graph_sha256, basis["graph_digest"])
        self.assertEqual(receipt.replacements[0].request_sha256,
                         basis["replacement_candidates"][0]["effective_request_sha256"])
        consent = FixtureConsent(receipt.digest, receipt.synthetic_maximum_cents, ACKNOWLEDGEMENT, True)
        reopened = V3Store(Store(self.legacy.root, require_existing=True), self.scope, initialize=False)
        restored = SyntheticRepairQuoteConsumer(reopened)
        receipt_match = restored.verify(receipt, consent, now=11)
        self.assertEqual(receipt_match.result, "synthetic_match")
        self.assertFalse(receipt_match.real_consent)
        self.assertFalse(receipt_match.ledger_mutated)
        self.assertFalse(receipt_match.provider_dispatch_authorized)
        self.assertEqual(self.counts(), counts)
        mutations = [
            (receipt, replace(consent, confirmed=False), 11),
            (receipt, replace(consent, acknowledgement="not exact"), 11),
            (receipt, replace(consent, synthetic_ceiling_cents=receipt.synthetic_maximum_cents + 1), 11),
            (receipt, replace(consent, receipt_sha256="a" * 64), 11),
            (replace(receipt, scope=TrustedScope("different_owner", "default")), consent, 11),
            (replace(receipt, run_id=str(uuid4())), consent, 11),
            (replace(receipt, replacements=()), consent, 11),
            (replace(receipt, graph_sha256="b" * 64), consent, 11),
            (receipt, consent, 130),  # Exact expiry is not acceptable.
        ]
        for potential, claimed, at in mutations:
            with self.subTest(candidate=potential, consent=claimed, now=at), self.assertRaises(ContinuityError):
                restored.verify(potential, claimed, now=at)
        cleared = self.assert_selection(self.call(self.path, data={"api_version": API_VERSION, "action": "clear",
            "expected_version": selected["version"]}), "cleared", generation=2)
        self.assert_selection(self.call(self.path, data=self.selection(cleared["version"])), "selected", generation=3)
        with self.assertRaises(ContinuityError) as stale:
            restored.verify(receipt, consent, now=12)
        self.assertEqual(stale.exception.code, "REPAIR_QUOTE_BASIS_STALE")
        fresh = restored.issue(self.run_id, now=12)
        self.assertEqual(receipt.graph_sha256, fresh.graph_sha256)
        self.assertNotEqual(receipt.digest, fresh.digest)
        self.assert_uncharged()

    def test_real_selection_restart_hold_clear_and_preserved_review(self):
        empty = self.assert_selection(self.call(self.path), "empty", generation=0)
        self.assertFalse(self.counts())
        old_review_path = f"/api/v3/runs/{self.run_id}/review-sessions/{self.review['session_id']}"
        _, _, before = self.call(old_review_path)
        selected = self.assert_selection(self.call(self.path, data=self.selection(empty["version"])),
                                         "selected", generation=1)
        self.assertEqual(selected["impact"]["affected_shots"], ["shot_0"])
        self.assertEqual(selected["impact"]["unchanged_shots"], ["shot_1"])
        self.assertTrue(selected["impact"]["export_reassessment_required"])
        self.assertEqual(selected["selection"]["previous"]["decision_id"], self.review["review"]["id"])
        self.studio = Studio(Store(self.legacy.root, require_existing=True), "local-offline-fixture")
        self.assertEqual(self.assert_selection(self.call(self.path), "selected", generation=1), selected)
        self.assertEqual(self.call(old_review_path)[2], before)
        export = self.assets.get(selected["selection"]["previous"]["export_revision_id"])
        file = self.assets.path(export, verify=True)
        original_bytes = file.read_bytes()
        file.write_bytes(b"Hosted fixture corruption")
        held = self.assert_selection(self.call(self.path), "held", generation=1)
        self.assertIsNone(held["impact"])
        self.assertEqual(held["version"], selected["version"])
        cleared = self.assert_selection(self.call(self.path, data={"api_version": API_VERSION, "action": "clear",
            "expected_version": selected["version"]}), "cleared", generation=2)
        self.assertEqual(self.call(self.path, data=self.selection(empty["version"]))[2]["code"],
                         "REPAIR_SELECTION_STALE")
        file.write_bytes(original_bytes)
        self.assertEqual(self.call(old_review_path)[2], before)
        self.assertEqual(self.assert_selection(self.call(self.path), "cleared", generation=2), cleared)
        self.assert_uncharged()

    def test_wsgi_authority_guards_and_same_manifest_other_run(self):
        self.assertEqual(self.call(self.path, headers={"HTTP_AUTHORIZATION": ""})[0], 401)
        self.assertEqual(self.call(self.path, scope="other")[0], 409)
        other_workspace = self.studio.workspaces.create("Separate offline workspace")
        cookie = self.studio.workspaces.cookie(other_workspace).split(";", 1)[0]
        self.assertEqual(self.call(self.path, scope=other_workspace, cookie=cookie)[0], 404)
        self.assertEqual(self.call(self.path, data=self.selection(),
                                   headers={"HTTP_ORIGIN": "https://other.invalid"})[0], 403)
        self.assertEqual(self.call(self.path, data={**self.selection(), "principal_id": "forged"})[0], 400)
        self.assertEqual(self.call(self.path.replace(self.run_id, str(uuid4())), data=self.selection())[0], 404)
        other_run = self.capture(self.previous, request_id="same-manifest-does-not-prove-lineage")
        other = self.submit_review(other_run)
        self.assertEqual(other["binding"]["manifest_sha256"], self.review["binding"]["manifest_sha256"])
        self.assertEqual(self.call(self.path.replace(self.run_id, other_run), data={**self.selection(),
            "session_id": other["session_id"]})[0], 409)
        self.assertEqual(self.call(self.prepare_path.replace(self.run_id, other_run),
            data={**self.prepare_request, "session_id": other["session_id"]})[0], 409)
        no_lineage = self.repair.save_impact(previous_binding=self.previous.asset.revision_id,
                                             proposed_binding=self.proposed.asset.revision_id)
        self.assertEqual(self.call(self.path, data={**self.selection(), "repair_revision": no_lineage.revision_id})[0], 409)
        with patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE": "1"}):
            self.assertEqual(self.call(self.path)[0], 404)
        self.studio.v3_repair_selection_enabled = False
        self.assertEqual(self.call(self.path)[0], 404)
        self.assertFalse(self.counts())
        self.assert_uncharged()

    def test_competing_owner_requests_publish_only_one_event_and_stale_ack_cannot_replay(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = tuple(pool.map(lambda _: self.call(self.path, data=self.selection()), range(2)))
        self.assertEqual(sorted([first[0], second[0]]), [200, 409])
        self.assertEqual(self.counts()["v3_repair_selection_events"], 1)
        self.assert_selection(self.call(self.path), "selected", generation=1)
        self.assertEqual(self.call(self.path, data=self.selection())[2]["code"], "REPAIR_SELECTION_STALE")
        self.assert_uncharged()

    def test_failure_after_real_append_rolls_back_schema_head_and_event(self):
        import cutline.v3.repair_selection_service as service
        original = service.append
        def fail_after_append(*args):
            original(*args)
            raise sqlite3.OperationalError("synthetic fault before commit")
        with patch.object(service, "append", side_effect=fail_after_append):
            self.assertEqual(self.call(self.path, data=self.selection())[0], 503)
        self.assertFalse(self.counts())
        self.assert_selection(self.call(self.path, data=self.selection()), "selected", generation=1)
        self.assert_uncharged()

    def test_transaction_shares_exact_reader_and_refuses_nested_writer(self):
        with self.store.tx(share_reads=True) as root:
            with self.store.tx(False) as child:
                self.assertIs(child, root)
            with self.assertRaises(Conflict):
                with self.store.tx():
                    self.fail("A nested writer was admitted")
        with self.store.tx(False) as reopened:
            self.assertIsNot(reopened, root)

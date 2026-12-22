"""Hosted WSGI tests of the real offline selection boundary; no provider calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import shutil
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

    fixture_environment = {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REPAIR_SELECTION": "1"}

    @classmethod
    def setUpClass(cls):
        # Build the same authenticated original once, with real Render and
        # Verify. Stop before Review or repair writes: each case must execute
        # its own Review, proposal, selection and journal behavior.
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.origin_template = Path(directory.name) / "studio"
        seed = cls()
        with patch.dict("os.environ", cls.fixture_environment, clear=True), \
                patch("socket.socket", side_effect=AssertionError("Offline only")) as socket:
            seed._open_fixture(cls.origin_template)
            seed._render_origin()
            seed.no_socket = socket
            seed.assert_uncharged()
            with seed.store.tx(False) as cx:
                seed.assertEqual(cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0], 1)
                seed.assertFalse(cx.execute("SELECT 1 FROM v3_nodes WHERE state != 'done'").fetchone())
                seed.assertFalse(cx.execute("SELECT 1 FROM v3_attempts WHERE state != 'completed'").fetchone())
        cls.origin_pins = (seed.run_id, seed.bible.revision_id, seed.previous.asset.revision_id)
        # Transactions and the native worker are done; checkpoint each real
        # SQLite file before copying the baseline. Refuse non-relocatable data
        # and any sidecar or link instead of guessing which bytes to copy.
        databases = sorted(cls.origin_template.rglob("*.sqlite3"))
        if seed.legacy.db not in databases:
            raise AssertionError("Origin fixture database is missing")
        for database in databases:
            if database.is_symlink() or not database.is_file():
                raise AssertionError("Invalid origin fixture database")
            with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True)) as cx:
                if cx.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise AssertionError("Origin fixture database is busy")
            if os.fsencode(cls.origin_template) in database.read_bytes():
                raise AssertionError("Origin fixture database is not relocatable")
        for path in cls.origin_template.rglob("*"):
            if (path.is_symlink() or not (path.is_dir() or path.is_file())
                    or path.name.endswith(("-wal", "-shm", "-journal"))):
                raise AssertionError(f"Origin fixture not quiescent: {path.relative_to(cls.origin_template)}")

    def setUp(self):
        self.hosted_tools_path = os.environ.get("PATH", os.defpath)
        self.temp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", self.fixture_environment, clear=True))
        self.no_socket = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        root = Path(self.temp) / "studio"
        if self._testMethodName == "test_bound_admission_and_preparation_replay_exact_origin_only":
            # Keep the end-to-end replay case independent of the fixture
            # snapshot, including the real submission and original render.
            self._open_fixture(root)
            self._render_origin()
        else:
            # copy2 copies bytes; no hardlink, shared DB or shared asset inode.
            shutil.copytree(self.origin_template, root)
            self._open_fixture(root, existing=True)
            self.run_id, bible_revision, binding_revision = self.origin_pins
            self.bible = self.assets.get(bible_revision)
            self.previous = self.service.revalidate(binding_revision)
            self.assertEqual(self.store.get_run(self.run_id)["state"], "review")
            self.assertFalse(self.counts())
        self._prepare_fixture_review()

    def _open_fixture(self, root, *, existing=False):
        self.legacy = Store(root, require_existing=existing)
        self.studio = Studio(self.legacy, "local-offline-fixture")
        self.auth = self.studio.credential
        self.scope = TrustedScope("owner", "default")
        self.store = V3Store(self.legacy, self.scope, initialize=not existing)
        self.assets = AssetStore(self.store)
        self.service = ContinuityService(self.store)
        self.repair = ContinuityRepairService(self.service)
        self.principal = ReviewPrincipal(self.scope, "test-offline-reviewer", "fixture-review-v1")

    def _render_origin(self):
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

    def _prepare_fixture_review(self):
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
            self.assertRegex(old[shot]["producer_custody_sha256"], r"^[a-f0-9]{64}$")
            self.assertNotIn("transport", old[shot])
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

    def test_private_app_binds_offline_quote_and_ack_without_spend_or_aba(self):
        from cutline.v3.repair_quote_rehearsal import ACKNOWLEDGEMENT, RepairQuoteRehearsal

        route = self.path.removesuffix("repair-selection")
        endpoint = route + "repair-quote-rehearsal"
        preview = endpoint + "/prepare"
        acknowledge = endpoint + "/acknowledge"
        clock = self.enterContext(patch.object(RepairQuoteRehearsal, "_now", return_value=100))
        self.assertEqual(self.call(endpoint)[0], 404)
        settings = {"CUTLINE_V3_REPAIR_QUOTE_REHEARSAL": "1", "CUTLINE_V3_REVIEW_UI": "1"}
        with patch.dict("os.environ", settings):
            self.studio = Studio(self.legacy, "local-offline-fixture")
        self.assertEqual(self.call(endpoint, headers={"HTTP_AUTHORIZATION": ""})[0], 401)
        self.assertEqual(self.call(endpoint)[2]["status"], "empty")
        self.assertTrue(self.call("/api/v3/repair-workbench")[2]["quote_rehearsal"])
        with patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE": "1"}):
            self.assertEqual(self.call(endpoint)[0], 404)

        def prepare(selection, request_id):
            evidence = self.call(route + "repair-quote-basis")[2]
            body = {"api_version": API_VERSION, "request_id": request_id,
                    "expected_version": selection["version"], "basis_sha256": evidence["basis_sha256"]}
            response = self.call(preview, data=body)
            self.assertEqual(response[0], 201, response[2])
            return body, response[2], evidence

        def approval(value):
            receipt = value["receipt"]
            return {"api_version": API_VERSION, "receipt_id": receipt["receipt_id"],
                    "receipt_sha256": value["receipt_sha256"], "synthetic_work_units": receipt["synthetic_work_units"],
                    "acknowledgement": ACKNOWLEDGEMENT, "confirmed": True}

        selected = self.assert_selection(self.call(self.path, data=self.selection()), "selected", generation=1)
        initial, first, basis = prepare(selected, "initial-rehearsal")
        self.assertEqual(self.call(preview, data=initial)[0], 200)
        self.assertEqual(self.call(preview, data={**initial, "maximum_provider_cost_cents": 1})[0], 400)
        receipt = first["receipt"]
        self.assertEqual(first["receipt_sha256"], digest_json(receipt))
        self.assertEqual(receipt["graph_sha256"], basis["graph_digest"])
        self.assertEqual(receipt["historical_sources"], basis["historical_sources"])
        self.assertEqual(receipt["affected_shots"], basis["affected_shots"])
        self.assertEqual(receipt["unchanged_shots"], basis["unchanged_shots"])
        self.assertEqual([{key: item for key, item in line.items() if key != "synthetic_work_units"}
                          for line in receipt["replacement_candidates"]], basis["replacement_candidates"])
        self.assertIsNone(receipt["maximum_provider_cost_cents"])
        self.assertFalse(receipt["is_paid_quote"])
        self.assertFalse(receipt["real_consent"])
        self.assertFalse(receipt["provider_dispatch_authorized"])
        consent = approval(first)
        for stale in ({**consent, "confirmed": False}, {**consent, "acknowledgement": "Different statement"},
                      {**consent, "receipt_sha256": "0" * 64}, {**consent, "synthetic_work_units": 9999}):
            self.assertEqual(self.call(acknowledge, data=stale)[0], 409)
        foreign_workspace = self.studio.workspaces.create("Separate rehearsal")
        cookie = self.studio.workspaces.cookie(foreign_workspace).split(";", 1)[0]
        self.assertEqual(self.call(endpoint, scope=foreign_workspace, cookie=cookie)[0], 404)
        self.assertEqual(self.call(acknowledge, data=consent, scope=foreign_workspace, cookie=cookie)[0], 404)
        with self.store.tx(False) as cx:
            before = {table: cx.execute("SELECT count(*) FROM " + table).fetchone()[0] for table in
                      ("v3_runs", "v3_attempts", "v3_spend_reservations", "v3_spend_holds", "budget_records")}
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_repair_rehearsal_acknowledgements").fetchone()[0], 0)

        preserve = next(item for item in receipt["historical_sources"] if item["status"] == "preserve")
        file = self.assets.path(self.assets.get(preserve["asset"]["revision_id"]), verify=True)
        bytes_ = file.read_bytes()
        try:
            file.write_bytes(b"The preserved local output changed.")
            self.assertEqual(self.call(acknowledge, data=consent)[0], 409)
        finally:
            file.write_bytes(bytes_)
        producer_id = preserve["producer_attempt_id"]
        with self.store.tx() as cx:
            self.assertEqual(tuple(cx.execute("SELECT transport,receipt FROM v3_attempts WHERE id=?",
                                             (producer_id,)).fetchone()), ("local", None))
            cx.execute("UPDATE v3_attempts SET transport='synthetic_offline' WHERE id=?", (producer_id,))
        try:
            fetched = self.call(route + "repair-quote-basis")
            self.assertEqual(fetched[0], 200, fetched[2])
            changed = fetched[2]
            held = next(item for item in changed["historical_sources"] if item["status"] == "preserve")
            self.assertEqual(held["asset"], preserve["asset"])
            self.assertEqual(held["original_request_sha256"], preserve["original_request_sha256"])
            self.assertIsNone(held["receipt_sha256"])
            self.assertEqual(changed["graph_digest"], basis["graph_digest"])
            self.assertNotEqual(held["producer_custody_sha256"], preserve["producer_custody_sha256"])
            self.assertNotEqual(changed["basis_sha256"], basis["basis_sha256"])
            self.assertFalse(changed["consent_available"])
            self.assertIsNone(changed["maximum_provider_cost_cents"])
            old_prepare = self.call(preview, data=initial)
            self.assertEqual((old_prepare[0], old_prepare[2]["code"]), (409, "REPAIR_REHEARSAL_STALE"))
            changed_prepare = self.call(preview, data={**initial, "request_id": "must-be-real-local",
                "basis_sha256": changed["basis_sha256"]})
            self.assertEqual((changed_prepare[0], changed_prepare[2]["code"]), (409, "REPAIR_REHEARSAL_HELD"))
            stale_ack = self.call(acknowledge, data=consent)
            self.assertEqual((stale_ack[0], stale_ack[2]["code"]), (409, "REPAIR_REHEARSAL_STALE"))
        finally:
            with self.store.tx() as cx:
                cx.execute("UPDATE v3_attempts SET transport='local' WHERE id=?", (producer_id,))
        with ThreadPoolExecutor(max_workers=2) as contenders:
            attempts = [contenders.submit(self.call, acknowledge, data=consent) for _ in range(2)]
            outcomes = [result.result() for result in attempts]
        self.assertEqual(sum(result[0] == 201 for result in outcomes), 1, outcomes)
        self.assertTrue(all(result[0] in (200, 201, 409) for result in outcomes), outcomes)
        confirmed = next(result for result in outcomes if result[0] == 201)
        verdict = confirmed[2]["acknowledgement"]
        self.assertEqual(verdict["receipt_sha256"], first["receipt_sha256"])
        self.assertFalse(verdict["real_consent"])
        self.assertFalse(verdict["provider_dispatch_authorized"])
        self.assertEqual(self.call(acknowledge, data=consent)[0], 200)
        self.assertEqual(self.call(endpoint)[2]["status"], "acknowledged")
        clock.return_value = receipt["expires_at"]
        self.assertEqual(self.call(acknowledge, data=consent)[2]["code"], "REPAIR_REHEARSAL_STALE")
        clock.return_value = 101
        _, pending, _ = prepare(selected, "replace-same-selection")
        self.assertNotEqual(pending["receipt_sha256"], first["receipt_sha256"])
        self.assertEqual(self.call(acknowledge, data=consent)[2]["code"], "REPAIR_REHEARSAL_STALE")

        cleared = self.assert_selection(self.call(self.path, data={"api_version": API_VERSION, "action": "clear",
            "expected_version": selected["version"]}), "cleared", generation=2)
        current = self.assert_selection(self.call(self.path, data=self.selection(cleared["version"])), "selected", generation=3)
        self.assertEqual(self.call(acknowledge, data=approval(pending))[2]["code"], "REPAIR_REHEARSAL_STALE")
        _, pre_restart, new_basis = prepare(current, "after-aba")
        self.assertEqual(new_basis["graph_digest"], basis["graph_digest"])
        self.assertNotEqual(pre_restart["receipt"]["basis_sha256"], first["receipt"]["basis_sha256"])
        with patch.dict("os.environ", settings):
            self.studio = Studio(Store(self.legacy.root, require_existing=True), "local-offline-fixture")
        self.assertEqual(self.call(endpoint)[2]["code"], "REPAIR_REHEARSAL_STALE")
        self.assertEqual(self.call(acknowledge, data=approval(pre_restart))[2]["code"], "REPAIR_REHEARSAL_STALE")
        _, restarted, _ = prepare(current, "after-restart")
        self.assertNotEqual(pre_restart["receipt"]["startup_epoch"], restarted["receipt"]["startup_epoch"])
        self.assertEqual(self.call(acknowledge, data=approval(restarted))[0], 201)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_repair_rehearsal_quotes").fetchone()[0], 4)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_repair_rehearsal_acknowledgements").fetchone()[0], 2)
            self.assertEqual({table: cx.execute("SELECT count(*) FROM " + table).fetchone()[0] for table in before}, before)
        self.assert_uncharged()

    def test_legacy_rehearsal_and_historical_receipt_hold_without_rewriting_evidence(self):
        from cutline.v3.repair_quote_rehearsal import ACKNOWLEDGEMENT, RepairQuoteRehearsal

        route = self.path.removesuffix("repair-selection")
        endpoint = route + "repair-quote-rehearsal"
        settings = {"CUTLINE_V3_REPAIR_QUOTE_REHEARSAL": "1", "CUTLINE_V3_REVIEW_UI": "1"}
        self.enterContext(patch.object(RepairQuoteRehearsal, "_now", return_value=100))
        with patch.dict("os.environ", settings):
            self.studio = Studio(self.legacy, "local-offline-fixture")
        selected = self.assert_selection(self.call(self.path, data=self.selection()), "selected", generation=1)
        finance_tables = ("v3_spend_reservations", "v3_spend_holds", "budget_records")
        with self.store.tx(False) as cx:
            prior_attempt_count = cx.execute("SELECT count(*) FROM v3_attempts").fetchone()[0]
            prior_finance = {table: [tuple(row) for row in cx.execute("SELECT * FROM " + table)]
                             for table in finance_tables}
        media = []
        for kind in ("_render", "_captions"):
            pinned = self.review["binding"]["artifacts"][kind]
            path = self.assets.path(self.assets.get(pinned["revision_id"]), verify=True)
            media.append((path, path.read_bytes()))

        read_custody = RepairQuoteReader._source_pins

        def legacy_sources(reader, cx, run_id, report):
            return [{key: value for key, value in item.items() if key != "producer_custody_sha256"}
                    for item in read_custody(reader, cx, run_id, report)]

        with patch.object(RepairQuoteReader, "_source_pins", legacy_sources):
            legacy_basis = self.call(route + "repair-quote-basis")[2]
            saved = self.call(endpoint + "/prepare", data={"api_version": API_VERSION,
                "request_id": "before-custody", "expected_version": selected["version"],
                "basis_sha256": legacy_basis["basis_sha256"]})
            self.assertEqual(saved[0], 201, saved[2])
        record = saved[2]["receipt"]
        current = self.call(route + "repair-quote-basis")[2]
        self.assertEqual(current["graph_digest"], legacy_basis["graph_digest"])
        self.assertNotEqual(current["basis_sha256"], legacy_basis["basis_sha256"])
        old_ack = {"api_version": API_VERSION, "receipt_id": record["receipt_id"],
            "receipt_sha256": saved[2]["receipt_sha256"], "synthetic_work_units": record["synthetic_work_units"],
            "acknowledgement": ACKNOWLEDGEMENT, "confirmed": True}
        for result in (self.call(endpoint), self.call(endpoint + "/acknowledge", data=old_ack)):
            self.assertEqual((result[0], result[2]["code"]), (409, "REPAIR_REHEARSAL_STALE"))

        # A saved operation identity remains historical evidence. Seeing it
        # does not qualify a local-only receipt or authorize consumption.
        source = next(item for item in current["historical_sources"] if item["status"] == "preserve")
        marker = "fixture-original-operation-receipt"
        with self.store.tx() as cx:
            cx.execute("UPDATE v3_attempts SET receipt=? WHERE id=?", (marker, source["producer_attempt_id"]))
        response = self.call(route + "repair-quote-basis")
        self.assertEqual(response[0], 200, response[2])
        held = response[2]
        observed = next(item for item in held["historical_sources"] if item["status"] == "preserve")
        self.assertRegex(observed["receipt_sha256"], r"^[a-f0-9]{64}$")
        self.assertNotIn(marker, json.dumps(held))
        self.assertNotEqual(observed["producer_custody_sha256"], source["producer_custody_sha256"])
        self.assertEqual(held["quote_status"], "held")
        self.assertIsNone(held["maximum_provider_cost_cents"])
        self.assertFalse(held["consent_available"])
        self.assertFalse(held["provider_dispatch_authorized"])
        result = self.call(endpoint + "/prepare", data={"api_version": API_VERSION,
            "request_id": "after-custody", "expected_version": selected["version"], "basis_sha256": held["basis_sha256"]})
        self.assertEqual((result[0], result[2]["code"]), (409, "REPAIR_REHEARSAL_HELD"))

        with self.store.tx(False) as cx:
            receipts = cx.execute("SELECT body,sha256 FROM v3_repair_rehearsal_quotes").fetchall()
            self.assertEqual(len(receipts), 1)
            self.assertEqual(json.loads(receipts[0]["body"]), record)
            self.assertEqual(receipts[0]["sha256"], saved[2]["receipt_sha256"])
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_repair_rehearsal_acknowledgements").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts").fetchone()[0], prior_attempt_count)
            # The seeded historical receipt is the only permitted exception.
            self.assertEqual([tuple(row) for row in cx.execute(
                "SELECT id, receipt FROM v3_attempts WHERE receipt IS NOT NULL ORDER BY id"
            )], [(source["producer_attempt_id"], marker)])
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts "
                                        "WHERE state IN ('dispatching','accepted','uncertain')").fetchone()[0], 0)
            for table in ("budget_records", "v3_spend_reservations", "account_suggestion_spend"):
                self.assertEqual(cx.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
            self.assertEqual({table: [tuple(row) for row in cx.execute("SELECT * FROM " + table)]
                              for table in finance_tables}, prior_finance)
        self.assertEqual([(path, path.read_bytes()) for path, _ in media], media)
        self.no_socket.assert_not_called()

    def test_dom_quote_impact_is_scoped_to_exact_selection_and_never_authorizes_writes(self):
        from test_v3_review_ui import HumanReviewUI

        with patch.dict("os.environ", {"CUTLINE_V3_REPAIR_QUOTE_REHEARSAL": "1", "CUTLINE_V3_REVIEW_UI": "1"}):
            self.studio = Studio(self.legacy, "local-offline-fixture")
        self.assertEqual(self.call(self.path, data=self.selection())[0], 200)
        basis_path = self.path.removesuffix("repair-selection") + "repair-quote-basis"
        counts = self.counts()
        reads = 0

        def caller(path, *, method, body, headers):
            nonlocal reads
            wsgi = {"HTTP_" + k.upper().replace("-", "_"): v for k, v in headers.items()
                    if k.lower() != "content-type"}
            raw = None if body is None else body.encode("utf-8")
            status, returned_headers, value = self.call(path, method=method, raw=raw, headers=wsgi)
            if path == basis_path and method == "GET":
                self.assertEqual(status, 200)
                self.assertEqual(value["quote_status"], "held")
                self.assertFalse(value["provider_dispatch_authorized"])
                self.assertFalse(value["consent_available"])
                self.assertEqual(value["affected_shots"], ["shot_0"])
                self.assertEqual(value["unchanged_shots"], ["shot_1"])
                reads += 1
                # Keep genuine service state intact; exercise the UI against
                # inconsistent representations of the successful read.
                if reads == 2:
                    value["selection_version"]["event_sha256"] = "0" * 64
                elif reads == 3:
                    value["scope"]["workspace_id"] = "f" * 32
                elif reads == 4:
                    value["affected_shots"] = ["shot_1"]
            return {"status": status, "headers": returned_headers,
                    "body": value.decode() if isinstance(value, bytes) else json.dumps(value)}

        with patch.dict("os.environ", {"PATH": self.hosted_tools_path}):
            calls = HumanReviewUI.dom(
                self, "repair_quote_impact", caller=caller, session_id=self.review["session_id"])
        self.assertEqual(reads, 4)
        self.assertFalse(any(record["method"] != "GET" for record in calls))
        self.assertEqual(self.counts(), counts)
        self.assert_uncharged()

    def test_dom_rehearsal_ack_readback_preserves_exact_offline_commit(self):
        from cutline.v3.repair_quote_rehearsal import RepairQuoteRehearsal
        from test_v3_review_ui import HumanReviewUI

        with patch.dict("os.environ", {"CUTLINE_V3_REPAIR_QUOTE_REHEARSAL": "1", "CUTLINE_V3_REVIEW_UI": "1"}):
            self.studio = Studio(self.legacy, "local-offline-fixture")
        self.assertEqual(self.call(self.path, data=self.selection())[0], 200)
        endpoint = self.path.removesuffix("repair-selection") + "repair-quote-rehearsal"
        counts = self.counts()
        ack_attempts = 0
        tables = ("v3_runs", "v3_attempts", "v3_spend_reservations", "v3_spend_holds", "budget_records")
        with self.store.tx(False) as cx:
            before = {table: cx.execute("SELECT count(*) FROM " + table).fetchone()[0] for table in tables}

        def caller(path, *, method, body, headers):
            nonlocal ack_attempts
            if path == endpoint + "/acknowledge" and method == "POST":
                ack_attempts += 1
            wsgi = {"HTTP_" + key.upper().replace("-", "_"): value for key, value in headers.items()
                    if key.lower() != "content-type"}
            raw = None if body is None else body.encode("utf-8")
            if path == endpoint + "/acknowledge" and method == "POST" and ack_attempts == 2:
                # A genuine stale refusal. The client-side transport strips its
                # body after verifying the exact server response.
                with patch.object(RepairQuoteRehearsal, "_now", return_value=10 ** 11):
                    status, returned_headers, value = self.call(path, method=method, raw=raw, headers=wsgi)
                self.assertEqual((status, value.get("code")), (409, "REPAIR_REHEARSAL_STALE"))
            else:
                status, returned_headers, value = self.call(path, method=method, raw=raw, headers=wsgi)
            return {"status": status, "headers": returned_headers,
                    "body": value.decode() if isinstance(value, bytes) else json.dumps(value)}

        with patch.dict("os.environ", {"PATH": self.hosted_tools_path}):
            calls = HumanReviewUI.dom(
                self, "repair_rehearsal_ack_readback", caller=caller, session_id=self.review["session_id"])
        self.assertEqual([(r["method"], r["path"].removeprefix(endpoint)) for r in calls
                          if r["path"].startswith(endpoint)],
                         [("POST", "/prepare"), ("POST", "/acknowledge"), ("GET", ""),
                          ("POST", "/prepare"), ("GET", ""), ("POST", "/prepare"),
                          ("POST", "/acknowledge")])
        self.assertEqual(ack_attempts, 2)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_repair_rehearsal_quotes").fetchone()[0], 3)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_repair_rehearsal_acknowledgements").fetchone()[0], 1)
            self.assertEqual({table: cx.execute("SELECT count(*) FROM " + table).fetchone()[0]
                              for table in tables}, before)
        self.assertEqual(self.counts(), counts)
        self.assert_uncharged()

    def test_dom_rehearsal_scope_loss_discards_late_result_until_fresh_check(self):
        from shutil import which
        from test_v3_review_ui import HumanReviewUI

        with patch.dict("os.environ", {"CUTLINE_V3_REPAIR_QUOTE_REHEARSAL": "1", "CUTLINE_V3_REVIEW_UI": "1"}):
            self.studio = Studio(self.legacy, "local-offline-fixture")
        self.assertEqual(self.call(self.path, data=self.selection())[0], 200)

        def caller(path, *, method, body, headers):
            wsgi = {"HTTP_" + key.upper().replace("-", "_"): value for key, value in headers.items()
                    if key.lower() != "content-type"}
            raw = None if body is None else body.encode("utf-8")
            status, returned_headers, value = self.call(path, method=method, raw=raw, headers=wsgi)
            return {"status": status, "headers": returned_headers,
                    "body": value.decode() if isinstance(value, bytes) else json.dumps(value)}

        # Keep the fixture environment scrubbed. Only the Node DOM scenario
        # needs the hosted runner's tool search path, as HumanReviewUI does.
        with patch.dict("os.environ", {"PATH": self.hosted_tools_path}):
            self.assertIsNotNone(which("node"), "The hosted Review DOM harness requires Node")
            calls = HumanReviewUI.dom(
                self, "repair_rehearsal_scope", caller=caller, session_id=self.review["session_id"])
        writes = [record for record in calls if record["method"] == "POST"]
        self.assertEqual(len(writes), 2)
        self.assertTrue(all(row["path"].endswith("/repair-quote-rehearsal/prepare") for row in writes))
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_repair_rehearsal_quotes").fetchone()[0], 2)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_repair_rehearsal_acknowledgements").fetchone()[0], 0)
        self.assert_uncharged()

    def test_real_selection_restart_hold_clear_and_preserved_review(self):
        template_db = self.origin_template / self.legacy.db.relative_to(self.legacy.root)
        self.assertFalse(self.legacy.db.samefile(template_db))
        template_db_bytes = template_db.read_bytes()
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
        template_file = self.origin_template / export.relative_path
        self.assertFalse(file.samefile(template_file))
        self.assertEqual(template_file.read_bytes(), original_bytes)
        file.write_bytes(b"Hosted fixture corruption")
        self.assertEqual(template_file.read_bytes(), original_bytes)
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
        self.assertEqual(template_db.read_bytes(), template_db_bytes)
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

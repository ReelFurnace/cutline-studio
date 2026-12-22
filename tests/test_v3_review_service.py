"""Durable review service tests over actual local MP4s, not human quality evidence.

All viewing/rating declarations below are simulated authenticated test records.
No person is impersonated, no creative approval is claimed and sockets are denied.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.server import Studio
from cutline.workspaces import Workspaces
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import TrustedScope, canonical, compile_execution, digest_json
from cutline.v3.quality_report import DIMENSIONS
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers
from cutline.v3.review_service import (PLAYBACK_ATTESTATION, RATING_ATTESTATION, SESSION_SECONDS,
                                     ReviewError, ReviewService)
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_render_fixture import SCRIPT, fixture_manifest


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")), "Actual local media tools required")
class ReviewServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = TemporaryDirectory()
        cls.fixtures = {}
        with patch("socket.socket", side_effect=AssertionError("Review fixtures cannot use a network")):
            for narrated in (False, True):
                directory = Path(cls.template.name) / ("narrated" if narrated else "silent")
                directory.mkdir()
                measured = synthesize_offline(SCRIPT, directory / "planning.wav") if narrated else None
                manifest = fixture_manifest(2, speech_metadata=measured)
                legacy = Store(directory / "workspace")
                store = V3Store(legacy, TrustedScope("owner", "default"))
                revision = compile_execution(canonical(manifest), capabilities=offline_profiles(), scope=store.scope).revision
                run_id = store.create(revision, request_id="actual-local-review-fixture")
                Worker(store, handlers=offline_handlers()).run_until_idle(run_id)
                if store.get_run(run_id)["state"] != "review":
                    raise AssertionError(store.get_run(run_id))
                cls.fixtures[narrated] = (legacy.root, run_id)

    @classmethod
    def tearDownClass(cls):
        cls.template.cleanup()

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        network = patch("socket.socket", side_effect=AssertionError("The review service cannot use a network"))
        network.start()
        self.addCleanup(network.stop)
        self.now = 2_000_000_000
        self.use_fixture(False)

    def use_fixture(self, narrated):
        source, self.run_id = self.fixtures[narrated]
        destination = Path(self.temp.name) / ("narrated" if narrated else "silent")
        shutil.copytree(source, destination)
        self.legacy = Store(destination, require_existing=True)
        self.store = V3Store(self.legacy, TrustedScope("owner", "default"))
        self.service = ReviewService(self.store, clock=lambda: self.now)

    def session(self, request_id="session-one"):
        return self.service.create_session(self.run_id, {"request_id": request_id})

    def evidence(self, session, kind="full_playback", *, request_id=None, start=0, end=None, **updates):
        value = {"request_id": request_id or kind, "kind": kind, "start_frame": start,
            "end_frame": session["binding"]["context"]["frames"] if end is None else end,
            "attestation": PLAYBACK_ATTESTATION, "note": "Simulated reviewer attestation for a local software test."}
        value.update(updates)
        return value

    def viewed(self, session):
        for kind in ("full_playback", "audio_playback", "caption_comparison"):
            if kind == "caption_comparison" and "caption_accuracy" not in session["applicable_dimensions"]:
                continue
            session = self.service.record_evidence(self.run_id, session["session_id"], self.evidence(session, kind))
        return session

    def ratings(self, session):
        ids = [e["id"] for e in session["evidence"]]
        return {"request_id": "ratings-one", "attestation": RATING_ATTESTATION, "dimensions": [
            {"dimension": dimension, "status": "pass" if dimension in session["applicable_dimensions"] else "not_applicable",
             "score": 5 if dimension in session["applicable_dimensions"] else None, "critical": False,
             "reason": "Simulated test rating; no actual human viewing or quality approval is claimed.",
             "evidence": ids if dimension in session["applicable_dimensions"] else []} for dimension in DIMENSIONS]}

    def submit(self, session, data=None):
        return self.service.submit(self.run_id, session["session_id"], data or self.ratings(session))

    def error(self, code, fn, *args):
        with self.assertRaises(ReviewError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(str(self.legacy.root), caught.exception.message)

    def test_server_binds_actual_measured_export_execution_and_rubric(self):
        value = self.session()
        render = AssetStore(self.store).get(self.store.artifact_for_run(self.run_id, "_render"))
        path = AssetStore(self.store).path(render)
        self.assertEqual(value["binding"]["artifacts"]["_render"]["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(value["binding"]["execution_digest"], self.store.load_revision(self.run_id).digest)
        self.assertEqual(value["binding"]["manifest_sha256"], digest_json(self.store.load_revision(self.run_id).manifest))
        self.assertEqual(value["binding"]["context"]["frames"], 720)
        self.assertTrue(value["reviewer"]["shared_owner_account"])
        self.assertFalse(value["reviewer"]["distinct_human_verified"])
        self.assertIn("factual_support", value["applicable_dimensions"])
        self.assertEqual(value["binding"]["factual_intent"], "unknown")
        self.assertNotIn("speech_intelligibility", value["applicable_dimensions"])
        self.assertNotIn("caption_accuracy", value["applicable_dimensions"])
        self.assertEqual(value["evidence"], [])
        self.assertFalse(value["quality_accepted"])
        self.assertFalse(value["production_qualified"])
        self.assertFalse(value["provider_dispatch_authorized"])
        self.assertNotIn(str(self.legacy.root), json.dumps(value))
        with self.legacy.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_unknown_factual_intent_stays_inconclusive_even_after_full_attestations(self):
        self.use_fixture(True)
        session = self.viewed(self.session())
        value = self.submit(session)
        rows = {row["dimension"]: row for row in value["review"]["decision"]["dimensions"]}
        self.assertTrue(all(row["status"] == "pass" for name, row in rows.items() if name != "factual_support"))
        self.assertEqual((rows["factual_support"]["status"], rows["factual_support"]["gate_reason"]),
                         ("inconclusive", "SOURCE_MAP_INCOMPLETE"))
        self.assertEqual(value["current_creative_status"], "inconclusive")
        self.assertIn("SOURCE_CONTEXT_UNAVAILABLE", value["review"]["decision"]["holds"])
        self.assertIn("SYNTHETIC_MEDIA_ONLY", value["review"]["decision"]["holds"])
        self.assertFalse(value["quality_accepted"])
        self.assertFalse(value["production_qualified"])

    def test_actual_narrated_export_without_complete_captions_cannot_attest_caption_comparison(self):
        self.use_fixture(True)
        assets = AssetStore(self.store)
        original = self.store.load_revision(self.run_id)
        audio = assets.get(self.store.artifact_for_run(self.run_id, "voice"))
        metadata = audio.metadata
        metadata.pop("alignment")
        unaligned = assets.ingest(assets.path(audio), asset_id="voice", kind="audio", metadata=metadata,
                                 provenance="owned_import")
        bindings = {node.asset_id: self.store.artifact_for_run(self.run_id, node.asset_id)
                    for node in original.nodes if node.kind in ("video", "audio")}
        bindings["voice"] = unaligned.revision_id
        # The admitted manifest is under the API limit, but its compiled graph
        # repeats shot state. A valid execution can exceed the technical-JSON cap.
        manifest = original.manifest
        manifest["entities"] = [{"id": "object_" + str(n), "description": "Software fixture object " + str(n)} for n in range(29)]
        for shot in manifest["shots"]:
            shot["entity_states"] = [{"entity_id": entity["id"], "start_state": "state " + "x" * 1970,
                "end_state": "state " + "x" * 1970, "change_reason": None} for entity in manifest["entities"]]
        self.assertLess(len(canonical(manifest).encode()), 262144)
        compiled = compile_execution(canonical(manifest), capabilities=offline_profiles(),
                                     scope=self.store.scope, asset_bindings=bindings)
        self.assertTrue(compiled.valid, compiled.issues)
        revision = compiled.revision
        self.assertGreater(len(canonical(revision.to_dict()).encode()), 262144)
        self.run_id = self.store.create(revision, request_id="missing-caption-alignment")
        Worker(self.store, handlers=offline_handlers()).run_until_idle(self.run_id)
        session = self.session()
        self.assertIn("caption_accuracy", session["applicable_dimensions"])
        self.assertFalse(session["binding"]["caption_evidence_available"])
        for kind in ("full_playback", "audio_playback"):
            session = self.service.record_evidence(self.run_id, session["session_id"], self.evidence(session, kind))
        self.error("REVIEW_CAPTIONS_UNAVAILABLE", self.service.record_evidence, self.run_id,
                   session["session_id"], self.evidence(session, "caption_comparison"))
        value = self.submit(session)
        row = next(row for row in value["review"]["decision"]["dimensions"] if row["dimension"] == "caption_accuracy")
        self.assertEqual((row["status"], row["gate_reason"]), ("inconclusive", "CAPTION_COMPARISON_REQUIRED"))

    def test_temporal_samples_do_not_mint_full_playback_or_audio_evidence(self):
        session = self.session()
        session = self.service.record_evidence(self.run_id, session["session_id"],
            self.evidence(session, "temporal_segment", start=30, end=60))
        value = self.submit(session)
        rows = {row["dimension"]: row for row in value["review"]["decision"]["dimensions"]}
        self.assertEqual(rows["motion_intent"]["gate_reason"], "FULL_PLAYBACK_REQUIRED")
        self.assertEqual(rows["sound_intent"]["status"], "inconclusive")
        self.assertEqual(len(value["evidence"]), 1)

    def test_explicit_failure_dominates_other_high_scores_and_inconclusive_checks(self):
        session = self.viewed(self.session())
        data = self.ratings(session)
        next(row for row in data["dimensions"] if row["dimension"] == "motion_intent").update(
            status="fail", score=5, critical=True, reason="Simulated critical mismatch in requested subject movement.")
        result = self.submit(session, data)
        self.assertEqual(result["current_creative_status"], "fail")
        self.assertFalse(result["quality_accepted"])

    def test_malformed_or_unavailable_ratings_are_retained_as_inconclusive(self):
        for index, dimensions in enumerate((None, [], [{"dimension": "motion_intent", "score": "five"}])):
            session = self.session("invalid-" + str(index))
            value = self.submit(session, {"request_id": "assessment", "attestation": RATING_ATTESTATION, "dimensions": dimensions})
            self.assertEqual(value["state"], "submitted")
            self.assertEqual(value["current_creative_status"], "inconclusive")
            self.assertEqual(value["review"]["decision"]["error"], "ASSESSMENT_UNAVAILABLE" if dimensions is None else "INVALID_ASSESSMENT")
        self.assertEqual(len(self.service.history(self.run_id)["sessions"]), 3)

    def test_trusted_context_flags_identity_and_paths_cannot_be_supplied(self):
        for field in ("scope", "reviewer_id", "reviewer_kind", "human", "provider", "production_qualified",
                      "artifact_sha256", "manifest_sha256", "technical_status", "source_map_complete", "nonfiction", "path"):
            self.error("REVIEW_FIELDS", self.service.create_session, self.run_id, {"request_id": "forged", field: True})
        session = self.session()
        self.error("REVIEW_FIELDS", self.service.record_evidence, self.run_id, session["session_id"],
                   self.evidence(session, artifact_sha256="a" * 64))
        data = self.ratings(session)
        data["reviewer_kind"] = "human"
        self.error("REVIEW_FIELDS", self.service.submit, self.run_id, session["session_id"], data)

    def test_explicit_attestation_kinds_and_measured_bounds_are_enforced(self):
        session = self.session()
        for updates, code in (({"attestation": True}, "REVIEW_ATTESTATION"),
                              ({"attestation": ""}, "REVIEW_ATTESTATION"),
                              ({"note": "unsafe\ntext"}, "REVIEW_ATTESTATION"),
                              ({"kind": "source_review"}, "REVIEW_EVIDENCE_KIND"),
                              ({"kind": ["full_playback"]}, "REVIEW_EVIDENCE_KIND"),
                              ({"end_frame": 721}, "REVIEW_EVIDENCE_BOUNDS"),
                              ({"start_frame": True}, "REVIEW_EVIDENCE_BOUNDS"),
                              ({"start_frame": 1}, "REVIEW_EVIDENCE_BOUNDS"),
                              ({"kind": "caption_comparison"}, "REVIEW_EVIDENCE_BOUNDS")):
            self.error(code, self.service.record_evidence, self.run_id, session["session_id"], self.evidence(session, request_id="invalid-evidence", **updates))
        self.assertEqual(self.service.session(self.run_id, session["session_id"])["evidence"], [])
        data = self.ratings(session)
        data["attestation"] = False
        self.error("REVIEW_ATTESTATION", self.service.submit, self.run_id, session["session_id"], data)

    def test_session_evidence_and_decision_idempotency_survive_restart(self):
        session = self.session()
        repeated = self.session()
        self.assertEqual(session["session_id"], repeated["session_id"])
        self.assertTrue(repeated["replayed"])
        evidence_request = self.evidence(session)
        session = self.service.record_evidence(self.run_id, session["session_id"], evidence_request)
        repeated = self.service.record_evidence(self.run_id, session["session_id"], evidence_request)
        self.assertTrue(repeated["replayed"])
        self.assertEqual(repeated["evidence"], session["evidence"])
        data = self.ratings(session)
        first = self.submit(session, data)
        restored = ReviewService(V3Store(Store(self.legacy.root, require_existing=True), self.store.scope), clock=lambda: self.now)
        second = restored.submit(self.run_id, session["session_id"], data)
        self.assertEqual(first["review"], second["review"])
        self.assertTrue(second["replayed"])
        self.assertEqual(first["reviewer"], second["reviewer"])
        self.assertEqual(len(restored.history(self.run_id)["sessions"]), 1)

    def test_changed_replays_or_new_evidence_after_submission_cannot_rewrite_history(self):
        session = self.session()
        request = self.evidence(session)
        session = self.service.record_evidence(self.run_id, session["session_id"], request)
        self.error("REVIEW_REPLAY_CONFLICT", self.service.record_evidence, self.run_id, session["session_id"], {**request, "note": "Changed evidence"})
        data = self.ratings(session)
        self.submit(session, data)
        self.error("REVIEW_REPLAY_CONFLICT", self.service.submit, self.run_id, session["session_id"], {**data, "request_id": "different"})
        self.error("REVIEW_SESSION_CONSUMED", self.service.record_evidence, self.run_id, session["session_id"],
                   self.evidence(session, "audio_playback"))

    def test_concurrent_lost_ack_retries_commit_one_evidence_and_one_decision(self):
        session = self.session()
        request = self.evidence(session)
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: self.service.record_evidence(self.run_id, session["session_id"], request), range(6)))
        self.assertEqual(len({r["evidence"][0]["id"] for r in results}), 1)
        session = results[0]
        data = self.ratings(session)
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: self.submit(session, data), range(6)))
        self.assertEqual(len({r["review"]["id"] for r in results}), 1)
        with self.legacy.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_evidence").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_decisions").fetchone()[0], 1)

    def test_failure_before_transaction_commit_cannot_leave_a_partial_decision(self):
        session = self.viewed(self.session())
        data = self.ratings(session)
        with patch.object(self.service, "_view", side_effect=RuntimeError("Simulated failure before commit")):
            with self.assertRaises(RuntimeError):
                self.submit(session, data)
        with self.legacy.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_decisions").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_evidence").fetchone()[0], 2)
        result = self.submit(session, data)
        self.assertEqual(result["state"], "submitted")
        self.assertFalse(result["replayed"])

    def test_foreign_session_evidence_run_and_workspace_do_not_cross_boundaries(self):
        first = self.viewed(self.session())
        second = self.session("second")
        data = self.ratings(first)
        value = self.service.submit(self.run_id, second["session_id"], data)
        self.assertEqual(value["review"]["decision"]["error"], "INVALID_ASSESSMENT")
        manifest = self.store.load_revision(self.run_id).manifest
        manifest["shots"][0]["purpose"] = "A new revision must receive its own review."
        revision = compile_execution(canonical(manifest), capabilities=offline_profiles(), scope=self.store.scope).revision
        other_run = self.store.create(revision, request_id="changed-execution")
        self.error("REVIEW_UNAVAILABLE", self.service.session, other_run, first["session_id"])
        self.error("REVIEW_UNAVAILABLE", self.service.submit, other_run, first["session_id"], self.ratings(first))
        catalog = Workspaces(self.legacy)
        workspace = catalog.create("Foreign review workspace")
        other = ReviewService(V3Store(catalog.store(workspace), TrustedScope("owner", workspace)))
        self.error("REVIEW_UNAVAILABLE", other.session, self.run_id, first["session_id"])
        self.error("REVIEW_UNAVAILABLE", other.history, self.run_id)
        with self.assertRaises(Conflict):
            ReviewService(V3Store(self.legacy, TrustedScope("different-account", "default")))

    def test_expiry_blocks_open_writes_but_preserves_identical_submitted_history(self):
        open_session = self.session("open")
        submitted = self.viewed(self.session("submitted"))
        data = self.ratings(submitted)
        prior = self.submit(submitted, data)
        self.now += SESSION_SECONDS
        self.error("REVIEW_SESSION_EXPIRED", self.service.submit, self.run_id, open_session["session_id"], self.ratings(open_session))
        self.error("REVIEW_SESSION_EXPIRED", self.service.create_session, self.run_id, {"request_id": "open"})
        replay = self.service.submit(self.run_id, submitted["session_id"], data)
        self.assertEqual(replay["review"], prior["review"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["state"], "submitted")

    def test_cancelled_state_holds_new_writes_and_replayed_old_verdict(self):
        session = self.viewed(self.session())
        data = self.ratings(session)
        old = self.submit(session, data)
        open_session = self.session("open")
        # Exercise an authoritative cancellation mismatch; the public cancel API
        # already rejects completed runs. Restoration/state changes must still hold.
        with self.legacy.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='cancelled',cancel_requested=1 WHERE id=?", (self.run_id,))
        self.error("REVIEW_RUN_HOLD", self.service.submit, self.run_id, open_session["session_id"], self.ratings(open_session))
        replay = self.submit(session, data)
        self.assertEqual(replay["review"], old["review"])
        self.assertEqual((replay["state"], replay["hold_reason"]), ("hold", "REVIEW_RUN_HOLD"))
        self.assertFalse(replay["current_binding"])
        self.assertFalse(replay["quality_accepted"])

    def test_rubric_change_invalidates_session_without_changing_prior_decision(self):
        session = self.viewed(self.session())
        data = self.ratings(session)
        prior = self.submit(session, data)
        opened = self.session("newer")
        with patch("cutline.v3.review_service.RUBRIC", "cutline.quality-rubric.future"):
            self.error("REVIEW_STALE", self.service.submit, self.run_id, opened["session_id"], self.ratings(opened))
            replay = self.submit(session, data)
            self.assertEqual(replay["hold_reason"], "REVIEW_STALE")
            self.assertEqual(replay["review"], prior["review"])

    def test_missing_or_changed_actual_render_bytes_hold_reviews_without_regeneration(self):
        session = self.session()
        render = AssetStore(self.store).get(self.store.artifact_for_run(self.run_id, "_render"))
        path = AssetStore(self.store).path(render)
        with path.open("r+b") as stream:
            stream.seek(64)
            byte = stream.read(1)
            stream.seek(64)
            stream.write(bytes((byte[0] ^ 1,)))
        self.error("REVIEW_ARTIFACT_HOLD", self.service.record_evidence, self.run_id, session["session_id"], self.evidence(session))
        held = self.service.session(self.run_id, session["session_id"])
        self.assertEqual(held["state"], "hold")
        self.assertEqual(held["evidence"], [])
        self.assertFalse(held["provider_dispatch_authorized"])

    def test_new_render_identity_requires_new_session_even_if_content_is_equal(self):
        session = self.session()
        before = session["binding"]["artifacts"]["_render"]
        with self.legacy.tx() as cx:
            cx.execute("UPDATE v3_nodes SET state='pending',asset_revision_id=NULL WHERE run_id=? AND kind IN ('render','verify')", (self.run_id,))
            cx.execute("UPDATE v3_runs SET state='queued' WHERE id=?", (self.run_id,))
        # This local fixture intentionally forces fresh derived artifacts. Paid
        # sources are never called; the current worker reuses completed inputs.
        with patch.object(self.store, "reusable_asset", return_value=None):
            Worker(self.store, handlers=offline_handlers()).run_until_idle(self.run_id)
        after = self.session("new-render")
        self.assertNotEqual(after["binding"]["artifacts"]["_render"]["revision_id"], before["revision_id"])
        self.error("REVIEW_STALE", self.service.submit, self.run_id, session["session_id"], self.ratings(session))
        self.assertEqual(self.service.session(self.run_id, session["session_id"])["hold_reason"], "REVIEW_STALE")
        self.assertEqual(len(self.service.history(self.run_id)["sessions"]), 2)

    def test_foreign_derived_artifact_pointer_is_not_a_valid_review_binding(self):
        session = self.session()
        asset = self.store.artifact_for_run(self.run_id, "shot_0")
        with self.legacy.tx() as cx:
            cx.execute("UPDATE v3_nodes SET asset_revision_id=? WHERE run_id=? AND kind='render'", (asset, self.run_id))
        self.error("REVIEW_ARTIFACT_HOLD", self.service.submit, self.run_id, session["session_id"], self.ratings(session))

    def test_review_history_cannot_be_overwritten_and_partial_schema_is_not_recreated(self):
        session = self.viewed(self.session())
        self.submit(session)
        for table in ("v3_review_schema", "v3_review_sessions", "v3_review_evidence", "v3_review_decisions"):
            for statement in (f"DELETE FROM {table}", f"UPDATE {table} SET rowid=rowid"):
                with self.assertRaises(sqlite3.IntegrityError), self.legacy.tx() as cx:
                    cx.execute(statement)
        with self.legacy.tx() as cx:
            cx.execute("DROP TRIGGER v3_review_evidence_no_update")
        self.error("REVIEW_SCHEMA_HOLD", ReviewService, self.store)
        self.error("REVIEW_SCHEMA_HOLD", self.service.history, self.run_id)
        with self.legacy.tx(False) as cx:
            self.assertIsNone(cx.execute("SELECT 1 FROM sqlite_master WHERE name='v3_review_evidence_no_update'").fetchone())
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_decisions").fetchone()[0], 1)

    def history_rows(self):
        with self.legacy.tx(False) as cx:
            self.assertEqual(cx.execute("PRAGMA recursive_triggers").fetchone()[0], 0)
            return {table: [dict(row) for row in cx.execute("SELECT rowid AS saved_rowid,* FROM " + table + " ORDER BY rowid")]
                    for table in ("v3_review_schema", "v3_review_sessions", "v3_review_evidence", "v3_review_decisions")}

    def assert_replacement_refused(self, table, row, *, explicit_rowid=None):
        values = {key: value for key, value in row.items() if key != "saved_rowid"}
        if explicit_rowid:
            values[explicit_rowid] = row["saved_rowid"]
        before = self.history_rows()
        for command in ("REPLACE", "INSERT OR REPLACE"):
            with self.subTest(table=table, command=command, rowid=explicit_rowid):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "Review history cannot be replaced"), self.legacy.tx() as cx:
                    cx.execute(command + " INTO " + table + " (" + ",".join(values) + ") VALUES (" +
                               ",".join("?" for _ in values) + ")", tuple(values.values()))
                self.assertEqual(self.history_rows(), before)

    def test_replace_and_insert_or_replace_cannot_replace_any_history_row(self):
        session = self.viewed(self.session())
        data = self.ratings(session)
        submitted = self.submit(session, data)
        for table, rows in self.history_rows().items():
            row = dict(rows[0])
            if table == "v3_review_decisions":
                value = json.loads(row["decision_json"])
                value.update(creative_status="pass", quality_accepted=True)
                row.update(decision_json=canonical(value), decision_sha256=digest_json(value))
            self.assert_replacement_refused(table, row)
        replay = self.submit(session, data)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["review"], submitted["review"])
        self.assertFalse(replay["quality_accepted"])
        # The guards do not prohibit the next legitimate append.
        self.assertNotEqual(self.session("fresh-after-replace-attempts")["session_id"], session["session_id"])

    def test_alternate_unique_key_cannot_replace_history_with_a_fresh_primary_id(self):
        self.submit(self.viewed(self.session()))
        for table, prefix in (("v3_review_sessions", "review_session_"),
                              ("v3_review_evidence", "evidence_"), ("v3_review_decisions", "review_")):
            row = dict(self.history_rows()[table][0])
            row["id"] = prefix + "f" * 32
            # The original request/session UNIQUE key still collides even
            # though the primary key is new. Both SQL replacement spellings fail.
            self.assert_replacement_refused(table, row)

    def test_rowid_alias_replacement_cannot_evade_primary_and_unique_key_guards(self):
        first = self.viewed(self.session())
        self.submit(first)
        other = self.session("unconsumed-for-rowid-test")
        for table, prefix in (("v3_review_sessions", "review_session_"),
                              ("v3_review_evidence", "evidence_"), ("v3_review_decisions", "review_")):
            for alias in ("rowid", "_rowid_", "oid"):
                row = dict(self.history_rows()[table][0])
                row["id"] = prefix + "e" * 32
                row["request_id"] = "new-logical-request-" + alias
                if table == "v3_review_decisions":
                    row["session_id"] = other["session_id"]
                self.assert_replacement_refused(table, row, explicit_rowid=alias)

    def test_saved_verdict_is_rederived_from_original_report_not_a_recomputed_checksum(self):
        session = self.viewed(self.session())
        data = self.ratings(session)
        self.submit(session, data)
        with self.legacy.tx() as cx:
            row = cx.execute("SELECT * FROM v3_review_decisions WHERE session_id=?", (session["session_id"],)).fetchone()
            forged = json.loads(row["decision_json"])
            forged.update(creative_status="pass", quality_accepted=True)
            # Simulate an already corrupted backup/unsupported old writer while
            # restoring the exact schema before read. The request stays intact.
            guard = cx.execute("SELECT sql FROM sqlite_master WHERE name='v3_review_decisions_no_update'").fetchone()[0]
            cx.execute("DROP TRIGGER v3_review_decisions_no_update")
            cx.execute("UPDATE v3_review_decisions SET decision_json=?,decision_sha256=? WHERE id=?",
                       (canonical(forged), digest_json(forged), row["id"]))
            cx.execute(guard)
        self.error("REVIEW_HISTORY_HOLD", self.service.session, self.run_id, session["session_id"])
        self.error("REVIEW_HISTORY_HOLD", self.service.history, self.run_id)
        self.error("REVIEW_HISTORY_HOLD", self.service.submit, self.run_id, session["session_id"], data)

    def test_changed_original_request_cannot_be_hidden_behind_an_unchanged_verdict(self):
        session = self.viewed(self.session())
        data = self.ratings(session)
        self.submit(session, data)
        with self.legacy.tx() as cx:
            row = cx.execute("SELECT * FROM v3_review_decisions WHERE session_id=?", (session["session_id"],)).fetchone()
            altered = json.loads(row["report_json"])
            altered["dimensions"][0].update(status="fail", score=1, critical=True)
            guard = cx.execute("SELECT sql FROM sqlite_master WHERE name='v3_review_decisions_no_update'").fetchone()[0]
            cx.execute("DROP TRIGGER v3_review_decisions_no_update")
            cx.execute("UPDATE v3_review_decisions SET report_json=?,request_digest=? WHERE id=?",
                       (canonical(altered), digest_json(altered), row["id"]))
            cx.execute(guard)
        self.error("REVIEW_HISTORY_HOLD", self.service.session, self.run_id, session["session_id"])

    def test_missing_replacement_guard_requires_explicit_history_restoration(self):
        session = self.session()
        with self.legacy.tx() as cx:
            cx.execute("DROP TRIGGER v3_review_sessions_no_replace")
        self.error("REVIEW_SCHEMA_HOLD", ReviewService, self.store)
        self.error("REVIEW_SCHEMA_HOLD", self.service.session, self.run_id, session["session_id"])

    def test_unknown_schema_objects_and_retention_caps_fail_closed(self):
        session = self.session()
        with patch("cutline.v3.review_service.MAX_SESSIONS_PER_RUN", 1):
            self.error("REVIEW_SESSION_LIMIT", self.service.create_session, self.run_id, {"request_id": "over-limit"})
        self.service.record_evidence(self.run_id, session["session_id"], self.evidence(session))
        with patch("cutline.v3.review_service.MAX_EVIDENCE_PER_SESSION", 1):
            self.error("REVIEW_EVIDENCE_LIMIT", self.service.record_evidence, self.run_id, session["session_id"], self.evidence(session, "audio_playback"))
        data = self.ratings(session)
        data["dimensions"] = "x" * 32768
        self.error("REVIEW_REPORT_SIZE", self.service.submit, self.run_id, session["session_id"], data)
        with self.legacy.tx() as cx:
            cx.execute("CREATE TABLE v3_review_future (version INTEGER)")
        self.error("REVIEW_SCHEMA_HOLD", ReviewService, self.store)

    def test_actual_authenticated_wsgi_routes_preserve_auth_origin_scope_and_body_guards(self):
        with patch.dict("os.environ", {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_DIRECTOR_JOURNAL": "1"}, clear=True):
            studio = Studio(self.legacy, "review-fixture-password")
        auth = "Basic " + base64.b64encode(b"owner:review-fixture-password").decode()
        def call(path, data=None, **headers):
            raw = json.dumps(data or {}).encode()
            environ = {"PATH_INFO": path, "REQUEST_METHOD": "GET" if data is None else "POST", "QUERY_STRING": "",
                "HTTP_AUTHORIZATION": auth, "HTTP_COOKIE": "", "HTTP_HOST": "localhost", "wsgi.url_scheme": "http",
                "HTTP_X_CUTLINE_INTENT": "studio", "HTTP_X_CUTLINE_WORKSPACE": "default",
                "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw), **headers}
            status = []
            body = b"".join(studio(environ, lambda value, _: status.append(int(value.split()[0]))))
            return status[0], json.loads(body) if body else {}
        endpoint = f"/api/v3/runs/{self.run_id}/review-sessions"
        body = {"api_version": API_VERSION, "request_id": "web-session"}
        self.assertEqual(call(endpoint, body, HTTP_AUTHORIZATION="")[0], 401)
        self.assertEqual(call(endpoint, body, HTTP_ORIGIN="https://foreign.invalid")[0], 403)
        self.assertEqual(call(endpoint, body, HTTP_X_CUTLINE_WORKSPACE="foreign")[0], 409)
        self.assertEqual(call(endpoint, {**body, "reviewer_kind": "human"})[0], 400)
        status, session = call(endpoint, body)
        self.assertEqual(status, 201, session)
        self.assertTrue(session["reviewer"]["shared_owner_account"])
        self.assertEqual(call(endpoint, body)[0], 200)
        session_url = endpoint + "/" + session["session_id"]
        def saved_rows():
            with self.store.tx(False) as cx:
                return {table: list(map(tuple, cx.execute("SELECT * FROM " + table + " ORDER BY rowid")))
                        for table in ("sqlite_master", "v3_runs", "v3_attempts", "v3_assets", "v3_review_sessions",
                                      "v3_review_evidence", "v3_review_decisions", "budget_records")}
        before_read = saved_rows()
        read_status, unrelated = call(session_url)
        self.assertEqual(read_status, 200, unrelated)
        self.assertNotIn("declared_factual_context", unrelated)
        self.assertEqual(saved_rows(), before_read)
        self.assertEqual(call(session_url, HTTP_AUTHORIZATION="")[0], 401)
        status, session = call(session_url + "/evidence", {"api_version": API_VERSION, **self.evidence(session)})
        self.assertEqual(status, 201, session)
        status, result = call(session_url + "/submit", {"api_version": API_VERSION, **self.ratings(session)})
        self.assertEqual(status, 201, result)
        self.assertFalse(result["production_qualified"])
        self.assertEqual(call(f"/api/v3/runs/{self.run_id}/reviews")[1]["sessions"][0]["review_id"], result["review"]["id"])


if __name__ == "__main__":
    unittest.main()

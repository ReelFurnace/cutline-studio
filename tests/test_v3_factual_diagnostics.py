"""Actual offline private evidence reader; no historic decisions are rewritten."""
from contextlib import contextmanager
import os
import sqlite3
from types import SimpleNamespace
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3 import factual_diagnostics
from cutline.v3.audio import synthesize_offline
from cutline.v3.director_execution import DirectorExecution
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.factual_diagnostics import PrivateFactualDiagnostics, read_factual_diagnostic
from cutline.v3.render import offline_handlers
from cutline.v3.review_service import ReviewService
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_render_fixture import fixture_manifest
import test_v3_director_execution as bridge_fixtures
import test_v3_director_journal as journal_fixtures


_TEXT = "The marker crossed at forty-two seconds."
_CLAIM = "marker-crossing"
_WRONG_CUT = "marker-wrong-cut"


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")), "Actual local fixture tools required")
class FactualDiagnosticReadTests(bridge_fixtures.BridgeFixture, unittest.TestCase):
    def setUp(self):
        journal_fixtures.DirectorJournalTests.setUp(self)
        self.assertIsNone(PrivateFactualDiagnostics.from_startup(self.studio))
        legacy = Store(Path(self.temp.name) / "foreign-review")
        with patch.dict(os.environ, {"CUTLINE_V3_FACTUAL_DIAGNOSTICS": "1", "CUTLINE_ENABLE_LIVE": "0"}):
            self.assertIsNone(PrivateFactualDiagnostics.from_startup(self.studio))
        with patch.dict(os.environ, {"CUTLINE_V3_FACTUAL_DIAGNOSTICS": "1", "CUTLINE_ENABLE_LIVE": "0",
                                     "CUTLINE_V3_REVIEW_UI": "1"}):
            self.studio = Studio(self.legacy, "director-fixture-only")
            self.foreign_studio = Studio(legacy, "foreign-fixture-only")
            self.capability = PrivateFactualDiagnostics.from_startup(self.studio)
            self.foreign_capability = PrivateFactualDiagnostics.from_startup(self.foreign_studio)
        self.setup_bridge()
        self.reader = ReviewService(self.bridge.store)
        isolated = V3Store(legacy, TrustedScope("other", "default"))

        @contextmanager
        def fixture_local_admission(*args, **kwargs):
            # Never installed as an app/host authorizer; permits constructing
            # an already-verified foreign test run, not just an empty store.
            yield SimpleNamespace(confirm=lambda **unused: None)

        self.foreign_reader = ReviewService(isolated)
        self.foreign_director = DirectorExecution(isolated, admission=fixture_local_admission)
        self.assertIsNotNone(self.capability)
        self.assertIsNotNone(self.foreign_capability)
        self.speech_measurement = synthesize_offline(_TEXT, Path(self.temp.name) / "measure-once.wav")

    def _arrange(self, marker, *, reader=None, director=None, finished=True):
        reader = self.reader if reader is None else reader
        director = self.bridge if director is None else director
        manifest = fixture_manifest(2, speech_metadata=self.speech_measurement)
        manifest["audio"][0]["text"] = _TEXT
        self.brief = {**self.brief, "brief": "Compare a saved marker caption and a quiet ending.",
                      "genre": "engineering explainer", "audience": "Local validation",
                      "factual_mode": "nonfiction", "narration": "english",
                      "duration_policy": dict(manifest["duration_policy"])}
        self.sources = [{"id": "bench", "title": "Caller-pasted note (unverified)",
                         "text": _TEXT, "url": "https://example.com/unverified-bench"}]
        context = director.journal.create_context({"request_id": "ctx-" + marker, "sources": self.sources})
        candidate = {"response_version": self.case["candidate"]["response_version"], "manifest": manifest,
                     "claims": [{"id": claim_id, "statement": _TEXT, "basis": "supported_claim",
                                 "source_ids": ["bench"], "event_ids": [event]}
                                for claim_id, event in ((_CLAIM, "event_0"), (_WRONG_CUT, "event_1"))]}
        journal = director.journal
        job = journal.create_job(self.payload(context=context, request="job-" + marker, responses=[canonical(candidate)]))
        self.assertEqual(journal.execute(job["job_id"])["state"], "valid_draft")
        plan = director.prepare(job["job_id"], self.confirmation("preview-" + marker))
        run = director.admit(plan["plan_id"], self.confirmation("run-" + marker))["id"]
        if not finished:
            return run, None
        Worker(reader.store, handlers=offline_handlers()).run_until_idle(run)
        self.assertEqual(reader.store.get_run(run)["state"], "review")
        session = reader.create_session(run, {"request_id": "inspect-" + marker})["session_id"]
        return run, session

    @staticmethod
    def _rows(reader):
        with reader.store.tx(False) as cx:
            return {tab: tuple(map(tuple, cx.execute("SELECT * FROM " + tab + " ORDER BY rowid"))) for tab in
                    ("sqlite_master", "v3_review_sessions", "v3_review_evidence", "v3_review_decisions",
                     "v3_runs", "v3_nodes", "v3_attempts", "v3_assets", "budget_records", "v3_spend_reservations")}

    def test_only_exact_current_bound_caption_locus_can_be_returned_without_factual_pass(self):
        first, current = self._arrange("bound")
        # A genuine second owner run is sufficient for cross-run scoping;
        # the scoped session lookup must deny before any render/status read.
        other, _ = self._arrange("other-run", finished=False)
        foreign_run, foreign_session = self._arrange("foreign-complete", reader=self.foreign_reader,
                                                       director=self.foreign_director)
        foreign = self.foreign_reader.session(foreign_run, foreign_session)
        self.assertTrue(foreign["current_binding"])
        self.assertEqual(foreign["binding"]["technical_status"], "pass")
        self.assertTrue(self.foreign_director.lineage(foreign_run)["current_binding"])
        before = self._rows(self.reader)
        foreign_before = self._rows(self.foreign_reader)
        live = read_factual_diagnostic(self.capability, self.reader, self.bridge, first, current, _CLAIM)
        self.assertEqual((live.status, live.source_status, live.spoken_status, live.on_screen_status,
                          live.depicted_event_status, live.gate),
                         ("inconclusive", "not_assessed", "not_assessed", "not_assessed", "not_assessed",
                          "SOURCE_AND_OBSERVED_MEDIA_UNASSESSED"))
        self.assertFalse(live.human_review or live.quality_accepted or live.production_qualified or live.provider_dispatch_authorized)
        self.assertEqual((live.caption.kind, live.caption.shot_id), ("retained_caption", "shot_0"))
        self.assertTrue(live.caption.caption_text_equals_declared_claim_after_cue_wrap_normalization)
        self.assertLess(live.caption.start_frame, live.caption.end_frame)
        self.assertLessEqual(live.caption.end_frame, 270)
        binding = self.reader.session(first, current)["binding"]
        self.assertEqual(live.caption.render_sha256, binding["artifacts"]["_render"]["sha256"])
        self.assertEqual(live.caption.caption_sha256, binding["artifacts"]["_captions"]["sha256"])
        self.assertEqual(live.caption.video_source_revision_id, binding["source_revisions"]["shot_0"])
        unavailable = [
            (self.reader, self.bridge, first, current, "not-in-the-plan", "DECLARED_CLAIM_UNAVAILABLE"),
            (self.reader, self.bridge, first, current, _WRONG_CUT, "CAPTION_LOCUS_UNAVAILABLE"),
            (self.reader, self.bridge, other, current, _CLAIM, "PRIVATE_REVIEW_UNAVAILABLE"),
            (self.foreign_reader, self.foreign_director, first, current, _CLAIM, "PRIVATE_REVIEW_UNAVAILABLE"),
            (self.reader, self.foreign_director, first, current, _CLAIM, "PRIVATE_REVIEW_UNAVAILABLE"),
        ]
        for service, director, run, session, claim, gate in unavailable:
            with self.subTest(gate=gate):
                held = read_factual_diagnostic(self.capability, service, director, run, session, claim)
                self.assertEqual((held.gate, held.status), (gate, "inconclusive"))
                self.assertIsNone(held.caption)
        with patch.object(self.reader, "clock", return_value=self.reader.session(first, current)["expires_at"]):
            expired = read_factual_diagnostic(self.capability, self.reader, self.bridge, first, current, _CLAIM)
        self.assertEqual(expired.gate, "PRIVATE_REVIEW_STALE")
        self.assertIsNone(expired.caption)
        retained = self.reader.assets.path(
            self.reader.assets.get(binding["artifacts"]["_captions"]["revision_id"]), verify=True)
        raw = retained.read_bytes()
        # Authority failure even with a fully populated, otherwise current,
        # distinct workspace and with capability bound to its exact local root.
        foreign_held = read_factual_diagnostic(self.foreign_capability, self.foreign_reader,
                                               self.foreign_director, foreign_run, foreign_session, _CLAIM)
        self.assertEqual(foreign_held.gate, "PRIVATE_REVIEW_UNAVAILABLE")
        self.assertIsNone(foreign_held.caption)
        with patch.dict(os.environ, {"CUTLINE_V3_FACTUAL_DIAGNOSTICS": "true", "CUTLINE_ENABLE_LIVE": "0"}):
            self.assertIsNone(PrivateFactualDiagnostics.from_startup(self.studio))
        with patch.dict(os.environ, {"CUTLINE_V3_FACTUAL_DIAGNOSTICS": "1", "CUTLINE_ENABLE_LIVE": "1"}):
            self.assertIsNone(PrivateFactualDiagnostics.from_startup(self.studio))
        self.assertIsNone(read_factual_diagnostic(None, self.reader, self.bridge, first, current, _CLAIM).caption)
        with self.assertRaises(TypeError):
            PrivateFactualDiagnostics(self.studio, object())
        # No fallback to historical Review path reopen logic, even if it would
        # otherwise exist and return the same saved session metadata.
        with (patch.object(self.reader, "_current", side_effect=AssertionError("legacy path not allowed")),
              patch.object(self.reader.assets, "path", side_effect=AssertionError("unchecked path not allowed"))):
            isolated_read = read_factual_diagnostic(self.capability, self.reader, self.bridge, first, current, _CLAIM)
            self.assertEqual(isolated_read, live)
        with patch.object(self.studio, "live", SimpleNamespace(deployment_enabled=True)):
            raised_gate = read_factual_diagnostic(self.capability, self.reader, self.bridge, first, current, _CLAIM)
            self.assertEqual(raised_gate.gate, "PRIVATE_REVIEW_UNAVAILABLE")
            self.assertIsNone(raised_gate.caption)
        with patch.object(self.reader, "_schema", side_effect=sqlite3.OperationalError("opaque workspace error")):
            failed = read_factual_diagnostic(self.capability, self.reader, self.bridge, first, current, _CLAIM)
            self.assertEqual(failed.gate, "PRIVATE_REVIEW_UNAVAILABLE")
            self.assertIsNone(failed.caption)

        backup = retained.with_suffix(".original")
        for strategy in ("symlink", "fifo", "directory", "changed_bytes"):
            retained.rename(backup)
            try:
                if strategy == "symlink":
                    retained.symlink_to(backup)
                elif strategy == "fifo":
                    os.mkfifo(retained, 0o600)
                elif strategy == "directory":
                    retained.mkdir()
                else:
                    retained.write_bytes(b"!" + raw[1:])
                held = read_factual_diagnostic(self.capability, self.reader, self.bridge, first, current, _CLAIM)
                self.assertEqual(held.status, "inconclusive")
                self.assertIsNone(held.caption)
            finally:
                if strategy == "directory":
                    retained.rmdir()
                else:
                    retained.unlink()
                backup.rename(retained)

        # Permit the entire first custody snapshot and exact caption locus;
        # change real bytes only as the fresh second snapshot begins.
        snapshot = factual_diagnostics._retained_snapshot
        snapshot_calls = 0

        def change_before_final_snapshot(*args, **kwargs):
            nonlocal snapshot_calls
            snapshot_calls += 1
            if snapshot_calls == 2:
                retained.write_bytes(b"!" + raw[1:])
            return snapshot(*args, **kwargs)

        try:
            with patch.object(factual_diagnostics, "_retained_snapshot", side_effect=change_before_final_snapshot):
                late = read_factual_diagnostic(self.capability, self.reader, self.bridge, first, current, _CLAIM)
            self.assertEqual(snapshot_calls, 2, "the first sealed observation must genuinely succeed")
            self.assertEqual(late.status, "inconclusive")
            self.assertIsNone(late.caption)
        finally:
            retained.write_bytes(raw)
        self.assertEqual(read_factual_diagnostic(self.capability, self.reader, self.bridge, first, current, _CLAIM), live)

        replacement = retained.with_suffix(".replacement")
        replacement.write_bytes(raw)
        real_open = os.open
        swapped = False

        def same_bytes_different_inode_after_open(file, flags, *args, **kwargs):
            nonlocal swapped
            fd = real_open(file, flags, *args, **kwargs)
            if file == retained.name and kwargs.get("dir_fd") is not None and not swapped:
                swapped = True
                retained.rename(backup)
                replacement.rename(retained)
            return fd

        try:
            with patch("cutline.v3.factual_retained_reads.os.open", side_effect=same_bytes_different_inode_after_open):
                racy = read_factual_diagnostic(self.capability, self.reader, self.bridge, first, current, _CLAIM)
            self.assertTrue(swapped)
            self.assertIsNone(racy.caption)
        finally:
            if swapped:
                retained.unlink()
                backup.rename(retained)
            else:
                replacement.unlink()
        self.assertEqual(self._rows(self.reader), before)
        self.assertEqual(self._rows(self.foreign_reader), foreign_before)

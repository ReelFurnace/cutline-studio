"""Independent ordinary boundaries for the explicit measured-edit increment.

Reuse the supplied real retained-source fixture, but do not regenerate its
three exported films. Every workspace here is disposable and sockets are denied.
"""
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
import copy
import unittest

from cutline.db import Store
from cutline.v3.api import API_VERSION
from cutline.v3.execution import TrustedScope
from cutline.v3.media_probe import MediaError
from cutline.v3.store import V3Store
from cutline.v3.timing_revisions import TimingError, TimingService
from cutline.v3.worker import Worker
from tools.v3_measured_timing_fixture import decisions
from tools.v3_render_fixture import fixture_manifest
import test_v3_timing_revisions as supplied


@unittest.skipUnless(supplied.shutil.which("ffmpeg") and supplied.shutil.which("ffprobe")
                     and supplied.shutil.which("prlimit"), "Actual local media tools required")
class TimingBoundaryReview(unittest.TestCase):
    setUpClass = classmethod(supplied.MeasuredTimingTests.setUpClass.__func__)
    tearDownClass = classmethod(supplied.MeasuredTimingTests.tearDownClass.__func__)
    setUp = supplied.MeasuredTimingTests.setUp
    request = supplied.MeasuredTimingTests.request
    preview = supplied.MeasuredTimingTests.preview
    error = supplied.MeasuredTimingTests.error
    snapshot = supplied.MeasuredTimingTests.snapshot

    def test_orphan_prefixed_objects_hold_without_creating_the_history_family(self):
        statements = (
            "CREATE VIEW v3_timing_orphan AS SELECT 1 AS value",
            "CREATE INDEX v3_timing_orphan ON ordinary_fixture(value)",
            "CREATE TRIGGER v3_timing_orphan AFTER INSERT ON ordinary_fixture BEGIN SELECT 1; END",
        )
        for index, statement in enumerate(statements):
            with self.subTest(kind=index):
                store = V3Store(Store(Path(self.temporary.name) / ("orphan-" + str(index))),
                                TrustedScope("owner", "default"))
                with store.tx() as cx:
                    cx.execute("CREATE TABLE ordinary_fixture(value INTEGER)")
                    cx.execute(statement)
                    before = [tuple(r) for r in cx.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name")]
                self.error("TIMING_SCHEMA_HOLD", TimingService, store)
                with store.tx(False) as cx:
                    self.assertEqual([tuple(r) for r in cx.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name")], before)
                    self.assertIsNone(cx.execute("SELECT 1 FROM sqlite_master WHERE name='v3_timing_schema'").fetchone())

    def test_other_account_cannot_select_a_parent_or_saved_timing_plan(self):
        proposal = self.preview()
        foreign = TimingService(V3Store(Store(Path(self.temporary.name) / "other-account"),
                                       TrustedScope("another_account", "default")))
        self.error("TIMING_PARENT_UNAVAILABLE", foreign.inputs, self.record["id"])
        self.error("TIMING_PLAN_UNAVAILABLE", foreign.get, proposal["plan_id"])
        self.error("TIMING_PLAN_UNAVAILABLE", foreign.admit, proposal["plan_id"],
                   {"request_id": "foreign-plan", "confirmed_offline": True})

    def test_source_binding_changed_during_admission_cannot_insert_a_child(self):
        proposal = self.preview()
        other_parent = self.records["two_voices_long_take"]["id"]
        with self.store.tx(False) as cx:
            replacement = cx.execute("SELECT asset_revision_id FROM v3_nodes WHERE run_id=? AND kind='audio' LIMIT 1",
                                     (other_parent,)).fetchone()[0]
            count = cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0]
        @contextmanager
        def admission(*args, **kwargs):
            with self.api.admission(*args, **kwargs) as ticket:
                # An ordinary mutable node pointer changes after measurement but
                # before V3Store's final transaction. No immutable guard is bypassed.
                with self.store.tx() as cx:
                    cx.execute("UPDATE v3_nodes SET asset_revision_id=? WHERE run_id=? AND kind='audio'",
                               (replacement, self.record["id"]))
                yield ticket
        service = TimingService(self.store, admission=admission)
        self.error("TIMING_SOURCE_BINDING", service.admit, proposal["plan_id"],
                   {"request_id": "source-changed-during-admission", "confirmed_offline": True})
        self.assertIsNone(self.store.lookup_request("source-changed-during-admission"))
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0], count)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_exact_admitted_retry_returns_history_after_parent_cancel_without_new_admission(self):
        proposal = self.preview()
        request = {"request_id": "retained-admission", "confirmed_offline": True}
        admitted = self.service.admit(proposal["plan_id"], request)
        self.store.cancel(self.record["id"])
        source = self.assets.get(proposal["sources"]["audio_voice"]["revision_id"])
        self.assets.path(source, verify=True).unlink()
        def forbidden_admission(*_args, **_kwargs):
            self.fail("Historical retry cannot acquire another admission")
        service = TimingService(self.store, admission=forbidden_admission)
        replay = service.admit(proposal["plan_id"], request)
        self.assertEqual(replay["id"], admitted["id"])
        self.assertTrue(replay["replayed"])
        self.assertFalse(replay["provider_dispatch_authorized"])
        self.assertFalse(service.get(proposal["plan_id"])["current_binding"])
        self.error("TIMING_PARENT_HOLD", service.admit, proposal["plan_id"],
                   {"request_id": "new-request-after-cancel", "confirmed_offline": True})
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_runs WHERE request_id='retained-admission'").fetchone()[0], 1)
            self.assertIsNone(cx.execute("SELECT id FROM v3_runs WHERE request_id='new-request-after-cancel'").fetchone())

    def test_source_seconds_use_rational_frame_rate_and_named_decisions_preserve_order(self):
        inputs = self.service.inputs(self.record["id"])
        for entry in inputs["video"]:
            source = self.assets.get(inputs["sources"][entry["shot_id"]]["revision_id"])
            metadata = source.metadata
            self.assertEqual((metadata["fps_num"], metadata["fps_den"]), (24, 1))
            available = Fraction(entry["available_frames_num"], entry["available_frames_den"])
            self.assertEqual(available, Fraction(metadata["duration_num"] * 30, metadata["duration_den"]))
            self.assertNotEqual(available, metadata["frame_count"])
        request = self.request()
        request["video"].reverse()
        proposal = self.preview(data=request)
        original_order = [e["id"] for e in self.record["manifest"]["timeline"]["video"]]
        self.assertEqual([e["id"] for e in proposal["timeline"]["video"]], original_order)
        self.assertEqual(proposal["execution"]["manifest"]["shots"], self.record["manifest"]["shots"])
        self.assertEqual(proposal["execution"]["manifest"]["duration_policy"], self.record["manifest"]["duration_policy"])

    def test_fully_silent_revision_preserves_declared_silence_without_an_audio_purchase(self):
        source = next(a for a in self.service.inputs(self.record["id"])["sources"].values() if a["kind"] == "video")
        manifest = fixture_manifest(2)
        plan = self.api.preview({"api_version": API_VERSION, "mode": "offline", "manifest": manifest,
                                 "asset_bindings": {s["id"]: source["revision_id"] for s in manifest["shots"]}})
        parent = self.api.admit({"api_version": API_VERSION, "plan_id": plan["plan_id"],
                                 "request_id": "silent-parent", "confirmed_offline": True})
        def local_hold(*_args):
            raise MediaError("ORIGINAL_LOCAL_EDIT_HOLD", "Fixture retains sources before editorial review.")
        Worker(self.store, handlers={"timeline": local_hold}).run_until_idle(parent["id"])
        before = self.snapshot(parent["id"])
        self.assertEqual(self.store.get_run(parent["id"])["state"], "hold")
        request = decisions(manifest, plan["digest"], [270, 450], request_id="silent-revision")
        proposal = self.service.preview(parent["id"], request)
        self.assertEqual(proposal["timeline"]["audio_policy"], "fully_silent")
        self.assertEqual(proposal["timeline"]["caption_status"], "not_applicable")
        self.assertEqual(proposal["speech_measurements"], {})
        self.assertEqual(proposal["timeline"]["audio"][0]["duration_frames"], 720)
        self.assertTrue(all(a["kind"] == "video" for a in proposal["sources"].values()))
        self.assertFalse(any(n["kind"] == "audio" for n in proposal["execution"]["nodes"]))
        self.assertEqual(proposal["cost"]["provider_calls"], 0)
        self.assertEqual(self.snapshot(parent["id"]), before)


if __name__ == "__main__":
    unittest.main()

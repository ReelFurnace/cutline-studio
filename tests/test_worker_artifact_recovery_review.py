"""Independent ordinary recovery invariants over the production supervisor.

Provider methods are injected fixtures and socket creation is denied by the
shared setup. This is scheduling/authority evidence, not visual qualification.
"""
import unittest
from unittest.mock import patch

from cutline import artifact_recovery
from cutline.legacy_polling import READ_LIMITS, RecoveryCursor
import test_worker_artifact_recovery as fixtures
from test_worker_supervisor import LoopStop


class ArtifactRecoveryReviewTests(unittest.TestCase):
    configure_sessions = fixtures.ArtifactRecoveryTests.configure_sessions
    store = fixtures.ArtifactRecoveryTests.store
    payload = fixtures.ArtifactRecoveryTests.payload
    call = fixtures.ArtifactRecoveryTests.call
    make_run = fixtures.ArtifactRecoveryTests.make_run
    resume = fixtures.ArtifactRecoveryTests.resume
    setUp = fixtures.ArtifactRecoveryTests.setUp
    accepted = fixtures.ArtifactRecoveryTests.accepted
    supervisor = fixtures.ArtifactRecoveryTests.supervisor
    finish = staticmethod(fixtures.ArtifactRecoveryTests.finish)
    local_runtime = fixtures.ArtifactRecoveryTests.local_runtime
    cursor = fixtures.ArtifactRecoveryTests.cursor
    download_cursor = fixtures.ArtifactRecoveryTests.download_cursor
    identity = fixtures.ArtifactRecoveryTests.identity
    health_events = fixtures.ArtifactRecoveryTests.health_events
    failed_fsync = staticmethod(fixtures.ArtifactRecoveryTests.failed_fsync)

    def retained(self, rid):
        with self.store().tx(False) as cx:
            run = cx.execute("SELECT provider_key_version,provider_models,manifest,recovery_only,cap,mode "
                             "FROM runs WHERE id=?", (rid,)).fetchone()
        return {"run": tuple(run), **self.identity(rid)}

    def phase(self, rid, phase):
        cursor = RecoveryCursor(self.store(), clock=self.clock.epoch, poll_delay=0)
        row = cursor.ensure(rid, "shot 1", fixtures.RECEIPT)
        if phase != "poll":
            row = cursor.update(row, phase=phase, locator=fixtures.URI, immediate=True)
        return row

    def assert_no_provider_work(self, adapter):
        self.assertEqual(adapter.submits + adapter.polls + adapter.files + adapter.downloads, [])

    def marked_read_preflight(self, phase):
        rid, _, folder = self.accepted()
        before = self.phase(rid, phase)
        identity = self.retained(rid)
        artifact_recovery.record_failure(self.store(), rid, "shot 1")
        adapter = fixtures.Adapter(self.clock)
        supervisor = self.supervisor()
        with self.local_runtime(adapter), patch("os.fsync", side_effect=self.failed_fsync(folder, lambda: True)):
            supervisor.serve(LoopStop(self.clock, until=1))
        self.assert_no_provider_work(adapter)
        after = self.cursor(rid)
        for key in ("phase", "receipt", "locator", "pins_digest", "deadline", "window", "poll_count",
                    "file_count", "download_count", "total_reads"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(self.retained(rid), identity)
        self.assertEqual(supervisor.workspace_status(self.accounts[0], "default")["reason_code"], "STORAGE_UNAVAILABLE")
        self.assertTrue(artifact_recovery.pending(self.store()))

    def test_marked_poll_preflight_failure_sends_no_get_and_consumes_no_read(self):
        self.marked_read_preflight("poll")

    def test_marked_file_status_preflight_failure_sends_no_get_and_consumes_no_read(self):
        self.marked_read_preflight("file")

    def exhausted_read_cap(self, phase):
        rid, _, _ = self.accepted()
        self.phase(rid, phase)
        column = {"poll": "poll_count", "file": "file_count", "download": "download_count"}[phase]
        with self.store().tx() as cx:
            cx.execute("UPDATE legacy_video_poll_cursor SET " + column + "=?,total_reads=? WHERE run_id=?",
                       (READ_LIMITS[phase], READ_LIMITS[phase], rid))
        before, identity = self.cursor(rid), self.retained(rid)
        artifact_recovery.record_failure(self.store(), rid, "shot 1")
        adapter = fixtures.Adapter(self.clock)
        with self.local_runtime(adapter), patch("cutline.artifact_recovery.probe_destination") as probe:
            self.supervisor().serve(LoopStop(self.clock, until=1))
        self.assertEqual(probe.call_count, 0)
        self.assert_no_provider_work(adapter)
        self.assertEqual(self.retained(rid), identity)
        after = self.cursor(rid)
        self.assertEqual((after["exhausted"], after[column], after["total_reads"]),
                         (1, READ_LIMITS[phase], READ_LIMITS[phase]))
        self.assertEqual((after["deadline"], after["window"], after["pins_digest"]),
                         (before["deadline"], before["window"], before["pins_digest"]))
        view = self.store().view(rid)
        self.assertEqual(view["state"], "hold")
        self.assertIn("bounded read window", view["public_error"])
        self.assertNotIn(artifact_recovery.RECOVERED_MESSAGE,
                         [event["message"] for event in view["events"]])

    def test_poll_cap_precedes_storage_probe_and_original_read(self):
        self.exhausted_read_cap("poll")

    def test_file_status_cap_precedes_storage_probe_and_original_read(self):
        self.exhausted_read_cap("file")

    def test_download_cap_precedes_storage_probe_and_original_read(self):
        self.exhausted_read_cap("download")

    def test_maximum_backoff_survives_restart_and_other_workspace_keeps_progressing(self):
        rid, _, folder = self.accepted()
        self.download_cursor(rid)
        identity = self.retained(rid)
        healthy = self.call("/api/runs", self.payload(), self.accounts[1])[1]["id"]
        adapter = fixtures.Adapter(self.clock)
        original_probe, probes = artifact_recovery.probe_destination, []
        def observed_probe(directory):
            probes.append(self.clock.now)
            return original_probe(directory)
        with self.local_runtime(adapter), patch("os.fsync", side_effect=self.failed_fsync(folder, lambda: True)), \
                patch("cutline.artifact_recovery.probe_destination", side_effect=observed_probe):
            first = self.supervisor()
            first.serve(LoopStop(self.clock, until=63))
            self.assertEqual(probes, [0, 2, 6, 14, 30, 62])
            self.assertEqual(self.store(self.accounts[1]).view(healthy)["state"], "review")
            restarted = self.supervisor()
            status = restarted.workspace_status(self.accounts[0], "default")
            self.assertEqual((status["status"], status["retry_after_seconds"]), ("deferred", 59))
            restarted.serve(LoopStop(self.clock, until=64))
        self.assertEqual(probes, [0, 2, 6, 14, 30, 62])
        self.assertEqual(self.retained(rid), identity)
        self.assertEqual(self.cursor(rid)["total_reads"], 0)
        self.assert_no_provider_work(adapter)
        self.assertEqual(self.health_events(), [("deferred", "STORAGE_UNAVAILABLE")] * 6)
        self.assertIsNone(restarted.fatal_reason)

    def test_recovering_one_marked_step_does_not_clear_another_pending_step(self):
        rid, _, _ = self.accepted()
        self.phase(rid, "poll")
        artifact_recovery.record_failure(self.store(), rid, "script")
        artifact_recovery.record_failure(self.store(), rid, "shot 1")
        class Pending(fixtures.Adapter):
            def poll(self, receipt):
                self.polls.append(receipt)
                return {"id": receipt, "status": "in_progress"}
            def describe_result(self, result):
                return {"locator": None, "inline": None}
        adapter = Pending(self.clock)
        supervisor = self.supervisor(delay=20)
        with self.local_runtime(adapter):
            supervisor.serve(LoopStop(self.clock, until=1))
        view = self.store().view(rid)
        self.assertEqual((view["state"], view["public_error"]), ("queued", artifact_recovery.WAITING_MESSAGE))
        self.assertEqual(adapter.polls, [fixtures.RECEIPT])
        self.assertEqual(adapter.submits + adapter.downloads, [])
        self.assertNotIn(artifact_recovery.RECOVERED_MESSAGE,
                         [event["message"] for event in view["events"]])
        with self.store().tx(False) as cx:
            reasons = {row["name"]: row["reason"] for row in cx.execute(
                "SELECT name,reason FROM steps WHERE run_id=?", (rid,))}
        self.assertIsNone(reasons["script"])
        self.assertEqual(reasons["shot 1"], artifact_recovery.WAITING_MESSAGE)
        self.assertEqual(supervisor.workspace_status(self.accounts[0], "default")["status"], "deferred")


if __name__ == "__main__":
    unittest.main()

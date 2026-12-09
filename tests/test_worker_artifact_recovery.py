"""Artifact faults exercise the production Supervisor.serve loop, offline.

The provider is an injected receipt-bound fixture; all network sockets are
blocked. Storage probes and atomic writes use the real local filesystem.
"""
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline import artifact_recovery, media
from cutline.engine import Engine
from cutline.legacy_polling import RecoveryCursor
from cutline.provider_settings import save_settings
from cutline.worker_supervisor import Supervisor
import test_admission_recovery as admission_tests
import test_run_actions as action_tests
from test_worker_supervisor import SimulatedClock, LoopStop

RECEIPT = "original-operation-123"
URI = "https://generativelanguage.googleapis.com/v1beta/files/original-video"
BYTES = b"original accepted video fixture bytes"


class Adapter:
    enabled = True

    def __init__(self, clock, downloaded=lambda: None):
        self.clock, self.downloaded = clock, downloaded
        self.polls, self.files, self.downloads, self.submits = [], [], [], []

    def poll(self, receipt):
        self.polls.append(receipt)
        return {"id": receipt, "status": "completed"}

    def describe_result(self, result):
        return {"locator": URI, "inline": None}

    def file_status(self, locator):
        self.files.append(locator)
        return "ACTIVE"

    def download_file(self, path, locator):
        self.downloads.append((self.clock.now, locator))
        path.write_bytes(BYTES)
        self.downloaded()

    def submit(self, shot):
        self.submits.append(shot)
        raise AssertionError("Recovery must not purchase another video")


class ArtifactRecoveryTests(unittest.TestCase):
    configure_sessions = admission_tests.AdmissionRoutes.configure_sessions
    store = admission_tests.AdmissionRoutes.store
    payload = admission_tests.AdmissionRoutes.payload
    call = admission_tests.AdmissionRoutes.call
    make_run = action_tests.RunActions.make_run
    resume = action_tests.RunActions.resume

    def setUp(self):
        admission_tests.AdmissionRoutes.setUp(self)
        no_network = patch("socket.socket", side_effect=AssertionError("Offline test cannot contact a provider"))
        no_network.start()
        self.addCleanup(no_network.stop)
        self.clock = SimulatedClock()

    def accepted(self):
        rid, pin = self.make_run(later_done=True)
        self.assertEqual(self.resume(rid)[1], 200)
        return rid, pin, self.store().root/rid

    def supervisor(self, *, extra=None, delay=0):
        def factory(member, workspace, store):
            worker = Engine(store, poll_delay=delay, clock=self.clock.epoch)
            real_run = worker.run
            def run(row):
                if extra is not None and extra(worker, member, row):
                    return
                if member != self.accounts[0]:
                    # This healthy workspace has an already-local fixture job.
                    self.finish(store, row["id"])
                else:
                    real_run(row)
            worker.run = run
            return worker
        return Supervisor(self.studio, engine_factory=factory, clock=self.clock.monotonic,
                          wall_clock=self.clock.epoch, jitter=lambda: 0.5)

    @staticmethod
    def finish(store, rid):
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state='review' WHERE id=?", (rid,))

    @contextmanager
    def local_runtime(self, adapter):
        with ExitStack() as stack:
            live = stack.enter_context(patch("cutline.engine.Live", return_value=adapter))
            stack.enter_context(patch("cutline.engine.shutil.which", return_value="offline-fixture"))
            stack.enter_context(patch("cutline.media.checked_clip"))
            stack.enter_context(patch("cutline.media.verify"))
            stack.enter_context(patch("cutline.media.render", side_effect=lambda path, *_: path.write_bytes(b"local verified export fixture")))
            yield live

    def cursor(self, rid):
        return RecoveryCursor(self.store(), clock=self.clock.epoch, poll_delay=0).get(rid, "shot 1", RECEIPT)

    def download_cursor(self, rid, *, deadline=None):
        recovery = RecoveryCursor(self.store(), clock=self.clock.epoch, poll_delay=0)
        row = recovery.ensure(rid, "shot 1", RECEIPT)
        row = recovery.update(row, phase="download", locator=URI, immediate=True)
        if deadline is not None:
            with self.store().tx() as cx:
                cx.execute("UPDATE legacy_video_poll_cursor SET deadline=? WHERE run_id=?", (deadline, rid))
        return self.cursor(rid)

    def identity(self, rid):
        with self.store().tx(False) as cx:
            return {
                "pin": cx.execute("SELECT provider_key_version FROM runs WHERE id=?", (rid,)).fetchone()[0],
                "step": tuple(cx.execute("SELECT state,request_id FROM steps WHERE run_id=? AND name='shot 1'", (rid,)).fetchone()),
                "budget": [tuple(row) for row in cx.execute("SELECT step,ceiling,disposition FROM budget_records WHERE run_id=? ORDER BY step", (rid,))],
            }

    def health_events(self):
        with self.studio.store.tx(False) as cx:
            return [tuple(row) for row in cx.execute("SELECT event,code FROM worker_health_events WHERE account=? ORDER BY id", (self.accounts[0],))]

    @staticmethod
    def failed_fsync(directory, active, *, directory_only=False):
        original = os.fsync
        def fsync(fd):
            path = Path(os.readlink(f"/proc/self/fd/{fd}"))
            affected = path == directory if directory_only else path == directory or directory in path.parents
            if affected and active():
                raise OSError("PRIVATE filesystem path and provider payload must not escape")
            return original(fd)
        return fsync

    def test_accepted_download_recovers_after_real_fsync_repair_and_supervisor_restart(self):
        rid, pin, folder = self.accepted()
        original = self.identity(rid)
        healthy = self.call("/api/runs", self.payload(), self.accounts[1])[1]["id"]
        fault = {"active": False, "restored": False}
        def downloaded():
            if not fault["restored"]:
                fault["active"] = True
        adapter = Adapter(self.clock, downloaded)
        first = self.supervisor()
        original_probe = artifact_recovery.probe_destination
        probes = []
        def probe(directory):
            probes.append(self.clock.now)
            original_probe(directory)
        def repair():
            if self.clock.now >= 5 and not fault["restored"]:
                self.assertEqual(self.store(self.accounts[1]).view(healthy)["state"], "review")
                self.assertEqual(self.cursor(rid)["download_count"], 1, "failed local probes must not consume another GET")
                self.assertEqual(self.identity(rid), original, "receipt, pin and reservations must survive the fault")
                fault.update(active=False, restored=True)
        with self.local_runtime(adapter) as live, patch("os.fsync", side_effect=self.failed_fsync(folder, lambda: fault["active"])), patch("cutline.artifact_recovery.probe_destination", side_effect=probe), self.assertLogs(level="WARNING") as logs:
            first.serve(LoopStop(self.clock, until=1))
            self.assertEqual(first.workspace_status(self.accounts[0], "default")["reason_code"], "STORAGE_UNAVAILABLE")
            self.assertEqual(self.store().view(rid)["public_error"], artifact_recovery.WAITING_MESSAGE)
            retained = self.cursor(rid)
            restarted = self.supervisor()
            self.assertEqual(restarted.workspace_status(self.accounts[0], "default")["retry_after_seconds"], 1)
            restarted.serve(LoopStop(self.clock, until=8, on_wait=repair))
        self.assertIsNone(restarted.fatal_reason)
        self.assertEqual(self.store().view(rid)["state"], "review")
        self.assertEqual(adapter.polls, [RECEIPT])
        self.assertEqual(adapter.files, [URI])
        self.assertEqual(adapter.downloads, [(0, URI), (6, URI)])
        self.assertEqual(probes, [0, 2, 6])
        self.assertEqual(adapter.submits, [])
        self.assertTrue(all(call.kwargs["key"] == "offline-not-a-real-provider-key" for call in live.call_args_list))
        self.assertEqual((folder/"shot-1.mp4").read_bytes(), BYTES)
        current = self.cursor(rid)
        self.assertEqual((current["deadline"], current["window"], current["pins_digest"]), (retained["deadline"], retained["window"], retained["pins_digest"]))
        self.assertEqual((current["poll_count"], current["file_count"], current["download_count"], current["total_reads"]), (1, 1, 2, 4))
        identity = self.identity(rid)
        self.assertEqual((identity["pin"], identity["step"]), (pin, ("done", RECEIPT)))
        self.assertEqual([row[:2] for row in identity["budget"]], [row[:2] for row in original["budget"]])
        self.assertEqual(self.health_events(), [("deferred", "STORAGE_UNAVAILABLE"), ("deferred", "STORAGE_UNAVAILABLE"), ("recovered", "HEALTHY")])
        view = self.store().view(rid)
        self.assertNotIn("PRIVATE", json.dumps(view)+" ".join(logs.output))
        events = [event for event in view["events"] if event["stage"] == artifact_recovery.MARKER_STAGE]
        self.assertEqual([event["message"] for event in reversed(events)], [artifact_recovery.WAITING_MESSAGE, artifact_recovery.RECOVERED_MESSAGE])

    def test_idle_and_unrelated_success_do_not_clear_pending_artifact_health(self):
        rid, _, folder = self.accepted()
        self.download_cursor(rid)
        adapter = Adapter(self.clock)
        def extra(worker, member, row):
            if member == self.accounts[0] and row["id"] != rid:
                self.finish(worker.store, row["id"])
                return True
        supervisor = self.supervisor(extra=extra)
        with self.local_runtime(adapter), patch("os.fsync", side_effect=self.failed_fsync(folder, lambda: True)):
            supervisor.serve(LoopStop(self.clock, until=1))
            with self.store().tx() as cx:
                cx.execute("UPDATE legacy_video_poll_cursor SET next_due=1010 WHERE run_id=?", (rid,))
            # Model two retained local-owner jobs with real capacity records.
            # Hosted Create deliberately admits only one active job/account;
            # this fixture does not alter or bypass that public route.
            request = str(uuid4())
            with self.studio.tenants.admission.slot(self.accounts[0], "default", request,
                                                   hosted=False, new_run=True) as ticket:
                unrelated = self.store().create("Retained local fixture", "Kore", "fixture", 0, request_id=request)
                ticket.confirm(run_id=unrelated, active=True)
            supervisor.serve(LoopStop(self.clock, until=5))
        self.assertEqual(self.store().view(unrelated)["state"], "review")
        self.assertEqual(self.store().view(rid)["state"], "queued")
        self.assertEqual(supervisor.workspace_status(self.accounts[0], "default")["status"], "deferred")
        self.assertTrue(artifact_recovery.pending(self.store()))
        self.assertEqual(self.health_events(), [("deferred", "STORAGE_UNAVAILABLE")])
        self.assertEqual((self.cursor(rid)["download_count"], adapter.downloads), (0, []))

    def test_unscoped_preparation_fault_is_not_acknowledged_by_earlier_completed_stages(self):
        rid, _, folder = self.accepted()
        RecoveryCursor(self.store(), clock=self.clock.epoch).ensure(rid, "shot 1", RECEIPT)
        fault = {"active": True}
        original_mkdir = Path.mkdir
        def mkdir(path, *args, **kwargs):
            if path == folder and fault["active"]:
                raise OSError("PRIVATE preparation path")
            return original_mkdir(path, *args, **kwargs)
        class Pending(Adapter):
            def poll(self, receipt):
                self.polls.append(receipt)
                return {"id": receipt, "status": "in_progress"}
            def describe_result(self, result):
                return {"locator": None, "inline": None}
        adapter = Pending(self.clock)
        supervisor = self.supervisor(delay=5)
        def repair():
            if self.clock.now >= 1:
                fault["active"] = False
        with self.local_runtime(adapter), patch.object(Path, "mkdir", autospec=True, side_effect=mkdir):
            supervisor.serve(LoopStop(self.clock, until=5, on_wait=repair))
        self.assertEqual(adapter.polls, [RECEIPT])
        self.assertEqual(self.store().view(rid)["state"], "queued")
        self.assertEqual(self.store().view(rid)["public_error"], artifact_recovery.WAITING_MESSAGE)
        self.assertEqual(supervisor.workspace_status(self.accounts[0], "default")["status"], "deferred")
        self.assertEqual(self.health_events(), [("deferred", "STORAGE_UNAVAILABLE")])

    def test_restart_between_run_marker_and_root_health_commit_recovers_backoff(self):
        rid, _, folder = self.accepted()
        self.download_cursor(rid)
        fault = {"active": False}
        adapter = Adapter(self.clock, lambda: fault.update(active=True))
        with self.local_runtime(adapter), patch("os.fsync", side_effect=self.failed_fsync(folder, lambda: fault["active"])):
            # Stop exactly after Engine commits its marker and propagates the
            # error: Supervisor has not yet recorded a health/backoff row.
            with self.assertRaises(artifact_recovery.ArtifactStorageError):
                Engine(self.store(), poll_delay=10, clock=self.clock.epoch).tick()
            self.assertEqual(self.cursor(rid)["next_due"], 1010)
            supervisor = self.supervisor(delay=10)
            self.assertEqual(self.health_events(), [])
            supervisor.serve(LoopStop(self.clock, until=1))
        self.assertEqual(self.store().view(rid)["state"], "queued")
        self.assertEqual(supervisor.workspace_status(self.accounts[0], "default")["reason_code"], "STORAGE_UNAVAILABLE")
        self.assertEqual(self.health_events(), [("deferred", "STORAGE_UNAVAILABLE")])
        self.assertEqual(adapter.downloads, [(0, URI)])
        self.assertEqual(self.cursor(rid)["total_reads"], 1)

    def test_window_expiry_during_backoff_becomes_explicit_hold_before_another_probe(self):
        rid, _, folder = self.accepted()
        original = self.identity(rid)
        self.download_cursor(rid, deadline=1001)
        adapter = Adapter(self.clock)
        supervisor = self.supervisor()
        with self.local_runtime(adapter), patch("os.fsync", side_effect=self.failed_fsync(folder, lambda: True)), patch("cutline.artifact_recovery.probe_destination", wraps=artifact_recovery.probe_destination) as probe:
            supervisor.serve(LoopStop(self.clock, until=6))
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(self.store().view(rid)["state"], "hold")
        self.assertIn("bounded read window", self.store().view(rid)["public_error"])
        row = self.cursor(rid)
        self.assertEqual((row["deadline"], row["window"], row["exhausted"], row["download_count"], row["total_reads"]), (1001, 1, 1, 0, 0))
        self.assertEqual(self.identity(rid), original)
        self.assertEqual(adapter.downloads, [])
        self.assertFalse(artifact_recovery.pending(self.store()))
        self.assertEqual(self.health_events(), [("deferred", "STORAGE_UNAVAILABLE"), ("recovered", "HEALTHY")])

    def test_window_expiring_inside_successful_probe_does_not_send_read(self):
        rid, _, _ = self.accepted()
        self.download_cursor(rid, deadline=1001)
        adapter = Adapter(self.clock)
        original_probe = artifact_recovery.probe_destination
        def slow_probe(directory):
            original_probe(directory)
            self.clock.now += 2
        with self.local_runtime(adapter), patch("cutline.artifact_recovery.probe_destination", side_effect=slow_probe):
            self.supervisor().serve(LoopStop(self.clock, until=3))
        self.assertEqual(self.store().view(rid)["state"], "hold")
        self.assertEqual((self.cursor(rid)["exhausted"], self.cursor(rid)["total_reads"]), (1, 0))
        self.assertEqual(adapter.downloads, [])

    def test_last_download_allowance_lost_to_write_failure_holds_without_an_extra_read(self):
        rid, _, folder = self.accepted()
        self.download_cursor(rid)
        with self.store().tx() as cx:
            cx.execute("UPDATE legacy_video_poll_cursor SET download_count=2,total_reads=2 WHERE run_id=?", (rid,))
        fault = {"active": False}
        adapter = Adapter(self.clock, lambda: fault.update(active=True))
        with self.local_runtime(adapter), patch("os.fsync", side_effect=self.failed_fsync(folder, lambda: fault["active"])), patch("cutline.artifact_recovery.probe_destination", wraps=artifact_recovery.probe_destination) as probe:
            self.supervisor().serve(LoopStop(self.clock, until=5))
        self.assertEqual(self.store().view(rid)["state"], "hold")
        self.assertIn("bounded read window", self.store().view(rid)["public_error"])
        row = self.cursor(rid)
        self.assertEqual((row["download_count"], row["total_reads"], row["window"], row["exhausted"]), (3, 3, 1, 1))
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(adapter.downloads, [(0, URI)])
        self.assertEqual(adapter.submits, [])

    def restore_completed_script(self, *, corrupt):
        rid, _ = self.make_run(accepted=False, later_done=True)
        self.assertEqual(self.resume(rid)[1], 200)
        path = self.store().root/rid/"script.json"
        original = path.read_bytes()
        if corrupt:
            path.write_bytes(b"invalid saved JSON")
        else:
            path.unlink()
        identity = self.identity(rid)
        adapter = Adapter(self.clock)
        restored = []
        def repair():
            if self.clock.now >= 2 and not restored:
                path.write_bytes(original)
                restored.append(True)
        with self.local_runtime(adapter) as live:
            supervisor = self.supervisor()
            supervisor.serve(LoopStop(self.clock, until=4, on_wait=repair))
        self.assertEqual(self.store().view(rid)["state"], "review")
        self.assertEqual(self.identity(rid), identity)
        self.assertEqual(live.call_count, 0, "local restoration must not load a provider")
        self.assertEqual(adapter.submits + adapter.polls + adapter.downloads, [])
        self.assertEqual(self.health_events(), [("deferred", "STORAGE_UNAVAILABLE"), ("recovered", "HEALTHY")])

    def test_missing_completed_artifact_recovers_after_local_restore_without_purchase(self):
        self.restore_completed_script(corrupt=False)

    def test_corrupt_completed_artifact_recovers_after_validated_local_restore(self):
        self.restore_completed_script(corrupt=True)

    def sync_write_failure(self, *, after_rename):
        rid = self.call("/api/runs", self.payload())[1]["id"]
        folder = self.store().root/rid
        folder.mkdir()
        calls, fault = [], {"active": True}
        def script(path):
            calls.append(self.clock.now)
            path.write_text(json.dumps(media.FIXTURE))
        def extra(worker, member, row):
            worker.stage(row, folder, "script", 0, "script.json", script,
                         provider="gemini", ceiling=10, validate=media.read_plan)
            self.finish(worker.store, row["id"])
            return True
        def repair():
            if self.clock.now >= 2:
                fault["active"] = False
        supervisor = self.supervisor(extra=extra)
        with patch("os.fsync", side_effect=self.failed_fsync(folder, lambda: fault["active"], directory_only=after_rename)):
            supervisor.serve(LoopStop(self.clock, until=4, on_wait=repair))
        self.assertEqual(calls, [0], "a synchronous accepted/uncertain request must never be submitted again")
        with self.store().tx(False) as cx:
            step = cx.execute("SELECT state,reason FROM steps WHERE run_id=? AND name='script'", (rid,)).fetchone()
            self.assertEqual(cx.execute("SELECT count(*),sum(ceiling) FROM budget_records WHERE run_id=?", (rid,)).fetchone()[:], (1, 10))
        view = self.store().view(rid)
        self.assertEqual((view["state"], step["state"]), ("review", "done") if after_rename else ("hold", "uncertain"))
        if not after_rename:
            self.assertIn("avoid charging twice", view["public_error"])
            self.assertFalse((folder/"script.json").exists())
        self.assertFalse(artifact_recovery.pending(self.store()))

    def test_synchronous_write_uncertainty_never_repeats_paid_request(self):
        self.sync_write_failure(after_rename=False)

    def test_synchronous_published_valid_artifact_is_adopted_after_directory_fsync_failure(self):
        self.sync_write_failure(after_rename=True)

    def test_missing_original_pin_during_storage_backoff_stays_user_action_hold(self):
        rid, pin, folder = self.accepted()
        self.download_cursor(rid)
        adapter = Adapter(self.clock)
        supervisor = self.supervisor()
        with self.local_runtime(adapter) as live, patch("os.fsync", side_effect=self.failed_fsync(folder, lambda: True)):
            supervisor.serve(LoopStop(self.clock, until=1))
            with self.store().tx() as cx:
                save_settings(cx, {"enabled": True, "key": "replacement-key-must-not-be-borrowed"})
                cx.execute("DELETE FROM cutline_provider_versions WHERE id=?", (pin,))
            supervisor.serve(LoopStop(self.clock, until=5))
        self.assertEqual(self.store().view(rid)["state"], "hold")
        self.assertIn("key pinned to this run", self.store().view(rid)["public_error"].lower())
        self.assertEqual(live.call_count, 1)
        self.assertEqual(adapter.downloads + adapter.submits, [])
        self.assertEqual(self.cursor(rid)["total_reads"], 0)
        self.assertFalse(artifact_recovery.pending(self.store()))
        self.assertEqual(self.health_events(), [("deferred", "STORAGE_UNAVAILABLE"), ("recovered", "HEALTHY")])

    def test_invalid_new_provider_media_remains_per_run_hold(self):
        rid, _, _ = self.accepted()
        self.download_cursor(rid)
        adapter = Adapter(self.clock)
        with self.local_runtime(adapter), patch("cutline.media.checked_clip", side_effect=media.MediaError("New provider output failed validation")):
            self.supervisor().serve(LoopStop(self.clock, until=5))
        self.assertEqual(self.store().view(rid)["state"], "hold")
        self.assertIn("failed validation", self.store().view(rid)["public_error"])
        self.assertEqual(adapter.downloads, [(0, URI)])
        self.assertEqual(adapter.submits, [])
        self.assertEqual(self.health_events(), [])
        self.assertFalse(artifact_recovery.pending(self.store()))

    def test_changed_saved_inline_bytes_wait_for_original_hash_and_recover_locally(self):
        rid, _, folder = self.accepted()
        recovery = RecoveryCursor(self.store(), clock=self.clock.epoch, poll_delay=0)
        row = recovery.save_inline(recovery.ensure(rid, "shot 1", RECEIPT), folder, BYTES)
        saved = folder/row["inline_name"]
        saved.write_bytes(b"x"*len(BYTES))
        adapter = Adapter(self.clock)
        restored = []
        def repair():
            if self.clock.now >= 2 and not restored:
                saved.write_bytes(BYTES)
                restored.append(True)
        with self.local_runtime(adapter):
            self.supervisor().serve(LoopStop(self.clock, until=4, on_wait=repair))
        self.assertEqual(self.store().view(rid)["state"], "review")
        self.assertEqual((folder/"shot-1.mp4").read_bytes(), BYTES)
        self.assertEqual(self.cursor(rid)["total_reads"], 0)
        self.assertEqual(adapter.polls + adapter.files + adapter.downloads + adapter.submits, [])
        self.assertEqual(self.health_events(), [("deferred", "STORAGE_UNAVAILABLE"), ("recovered", "HEALTHY")])

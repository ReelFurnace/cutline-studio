from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline.db import Conflict, Store
from cutline.publishing import FUTURE_YOUTUBE_INSERT, Publishing


class PublishingTests(unittest.TestCase):
    CHANNEL = "UC" + "a" * 22
    NOW = datetime(2026,12,7,0,0,tzinfo=timezone.utc).timestamp()
    DUE = "2026-12-07T00:01:00Z"

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(directory.name)
        self.now = self.NOW
        self.publisher = Publishing(self.store,clock=lambda:self.now)
        self.run_id = self.store.create("A Short to rehearse","Kore","fixture",0)
        (self.store.root / self.run_id).mkdir()
        self.video = self.store.root / self.run_id / "video.mp4"
        self.video.write_bytes(b"saved fixture export")
        self.request = str(uuid4())
        self.export_done()

    def export_done(self, *, approved=True):
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state=? WHERE id=?", ("approved" if approved else "review",self.run_id))
            cx.execute(
                "INSERT OR IGNORE INTO steps(run_id,name,ordinal,state,artifact)"
                " VALUES (?,'export',20,'done','video.mp4')", (self.run_id,),
            )

    def create(self, **kwargs):
        options = {"run_id":self.run_id, "scheduled_at":self.DUE, "request_id":self.request}
        return self.publisher.create(**(options | kwargs))

    def publish_events(self):
        return [x["message"] for x in self.store.view(self.run_id)["events"] if x["stage"]=="publish"]

    def test_requires_approved_run_and_saved_export_evidence(self):
        self.export_done(approved=False)
        with self.assertRaisesRegex(Conflict,"Only an approved"):
            self.create()
        self.export_done()
        with self.store.tx() as cx:
            cx.execute("DELETE FROM steps WHERE run_id=?", (self.run_id,))
        with self.assertRaisesRegex(Conflict,"MP4 is not available"):
            self.create()
        self.export_done()
        self.video.write_bytes(b"")
        with self.assertRaisesRegex(Conflict,"MP4 is not available"):
            self.create()
        self.video.unlink()
        self.video.symlink_to("/dev/null")
        with self.assertRaisesRegex(Conflict,"MP4 is not available"):
            self.create()
        self.assertEqual(self.publisher.list(),[])

    def test_timezone_normalization_idempotency_and_payload_conflict(self):
        first = self.create(scheduled_at="2026-12-07T05:31:00+05:30")
        self.assertEqual(first["scheduled_at"],self.DUE)
        self.assertEqual(first["mode"],"dry_run")
        self.assertNotIn("request_id",first)
        self.assertIsNone(first["channel_id"])
        self.assertEqual(first,self.create())
        self.assertEqual(self.publisher.list(run_id=self.run_id),[first])
        with self.assertRaisesRegex(Conflict,"different schedule"):
            self.create(scheduled_at="2026-12-07T00:02:00Z")
        with self.assertRaisesRegex(Conflict,"already has a pending"):
            self.create(request_id=str(uuid4()))
        self.assertEqual(len(self.publish_events()),1)

    def test_requires_valid_bounded_time(self):
        for value in (
            "", None, 1765065600, "2026-12-07T00:01:00", "2026-12-07T00:01:00-00:00",
            "2026-12-07T00:01:00+00:61", "2026-12-07T00:01:00+24:00",
            "2026-12-07T00:01:00+01:00:45", "2026-02-31T00:01:00Z",
            "2026-12-06T23:59:59Z", "2026-12-07T00:00:00Z", "2027-12-07T00:00:00.000001Z",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.create(scheduled_at=value)
        self.assertEqual(
            self.create(scheduled_at="2027-12-07T00:00:00.000000Z")["scheduled_at"],
            "2027-12-07T00:00:00Z",
        )

    def test_channel_is_optional_but_must_be_in_verified_snapshot_when_used(self):
        with self.assertRaisesRegex(ValueError,"valid YouTube channel"):
            self.create(channel_id="invalid")
        with self.assertRaisesRegex(Conflict,"Choose a connected"):
            self.create(channel_id=self.CHANNEL)
        with self.assertRaisesRegex(Conflict,"Choose a connected"):
            self.create(channel_id=self.CHANNEL,connected_channel_ids=self.CHANNEL)
        first = self.create(channel_id=self.CHANNEL,connected_channel_ids=(self.CHANNEL,))
        self.assertEqual(first["channel_id"],self.CHANNEL)
        self.assertEqual(self.create(channel_id=self.CHANNEL),first)  # idempotent read after expiry
        self.assertEqual(dict(FUTURE_YOUTUBE_INSERT),
                         {"privacyStatus":"private","notifySubscribers":False})

    def test_restart_and_concurrent_due_ticks_simulate_once_without_provider_or_media_changes(self):
        first = self.create()
        before = self.video.read_bytes()
        self.now += 59
        self.assertEqual(self.publisher.tick(),[])
        self.now += 1
        second = Publishing(Store(self.store.root),clock=lambda:self.now)
        start = Barrier(2)

        def tick(worker):
            start.wait(timeout=3)
            return worker.tick()

        with patch("socket.create_connection",side_effect=AssertionError("unexpected network")):
            with ThreadPoolExecutor(max_workers=2) as pool:
                a, b = pool.map(tick,(self.publisher,second))
        self.assertEqual(len(a + b),1)
        [result] = a + b
        self.assertEqual(result["id"],first["id"])
        self.assertEqual(result["state"],"simulated")
        self.assertEqual(result["finished_at"],self.DUE)
        self.assertEqual(self.publisher.tick(),[])
        self.assertEqual(self.create(),result)
        self.assertEqual(self.store.view(self.run_id)["state"],"approved")
        self.assertEqual(self.store.view(self.run_id)["exposure"],0)
        self.assertEqual(self.video.read_bytes(),before)
        self.assertEqual(self.publish_events(),[
            "Publishing rehearsal completed; nothing was uploaded",
            "Publishing rehearsal scheduled; no upload will be sent",
        ])
        with self.assertRaisesRegex(Conflict,"Only a pending"):
            self.publisher.cancel(first["id"])

    def test_concurrent_replays_create_one_schedule(self):
        start = Barrier(2)

        def create(_):
            start.wait(timeout=3)
            return self.create()

        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(create,range(2))
        self.assertEqual(a,b)
        self.assertEqual(self.publisher.list(),[a])
        self.assertEqual(len(self.publish_events()),1)

    def test_cancel_is_idempotent_never_runs_and_frees_pending_slot(self):
        first = self.create()
        cancelled = self.publisher.cancel(first["id"])
        self.assertEqual(cancelled["state"],"cancelled")
        self.assertEqual(self.publisher.cancel(first["id"]),cancelled)
        self.now += 60
        self.assertEqual(self.publisher.tick(),[])
        self.assertEqual(self.create(),cancelled)
        second = self.create(request_id=str(uuid4()),scheduled_at="2026-12-07T00:02:00Z")
        self.assertNotEqual(first["id"],second["id"])
        self.assertEqual(self.publisher.list(),[second,cancelled])

    def test_cancel_and_tick_race_has_one_terminal_event(self):
        first = self.create()
        self.now += 60
        start = Barrier(2)

        def cancel():
            start.wait(timeout=3)
            try:
                return self.publisher.cancel(first["id"])["state"]
            except Conflict:
                return "lost"

        def tick():
            start.wait(timeout=3)
            return self.publisher.tick()

        with ThreadPoolExecutor(max_workers=2) as pool:
            cancel_result, tick_result = pool.submit(cancel), pool.submit(tick)
            final = cancel_result.result(), len(tick_result.result())
        self.assertIn(final,(("cancelled",0),("lost",1)))
        self.assertEqual(self.publisher.list()[0]["state"], "cancelled" if final[1]==0 else "simulated")
        self.assertEqual(len(self.publish_events()),2)

    def test_missing_due_export_blocks_without_simulating_then_new_schedule_can_be_created(self):
        self.create()
        self.video.unlink()
        self.now += 60
        [blocked] = self.publisher.tick()
        self.assertEqual(blocked["state"],"blocked")
        self.assertIn("MP4 is not available",blocked["reason"])
        self.assertEqual(self.publisher.tick(),[])
        self.video.write_bytes(b"export restored")
        next_rehearsal = self.create(request_id=str(uuid4()),scheduled_at="2026-12-07T00:02:00Z")
        self.assertEqual(next_rehearsal["state"],"scheduled")

    def test_failed_tick_transaction_keeps_schedule_due_and_emits_success_only_on_retry(self):
        self.create()
        self.now += 60
        with patch.object(self.store,"event",side_effect=RuntimeError("pretend crash")):
            with self.assertRaisesRegex(RuntimeError,"pretend crash"):
                self.publisher.tick()
        self.assertEqual(self.publisher.list()[0]["state"],"scheduled")
        self.assertEqual(len(self.publish_events()),1)
        self.assertEqual(self.publisher.tick()[0]["state"],"simulated")
        self.assertEqual(len(self.publish_events()),2)


if __name__ == "__main__":
    unittest.main()

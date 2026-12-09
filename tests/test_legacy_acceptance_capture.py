"""Crash probes at the durable acceptance boundary; providers never contacted."""
import base64
from contextlib import contextmanager
import json
import sqlite3
import unittest
from unittest.mock import patch

from cutline import providers
import test_legacy_cooperative_polling as polling


class OneTick:
    def __init__(self):
        self.calls = 0

    def is_set(self):
        self.calls += 1
        return self.calls > 1

    def wait(self, seconds):
        pass


class AcceptanceCapture(unittest.TestCase):
    setUp = polling.CooperativePolling.setUp
    worker = polling.CooperativePolling.worker
    cursor = polling.CooperativePolling.cursor
    assert_retained = polling.CooperativePolling.assert_retained

    def crash_at_acceptance_commit(self, initial):
        worker = self.worker(delay=0)
        original_tx = self.store.tx
        fired = False

        @contextmanager
        def boundary(write=True, **kwargs):
            nonlocal fired
            accepted = False
            with original_tx(write, **kwargs) as cx:
                before = cx.execute("SELECT state FROM steps WHERE run_id=? AND name='shot 1'",
                                    (self.rid,)).fetchone()
                yield cx
                after = cx.execute("SELECT state FROM steps WHERE run_id=? AND name='shot 1'",
                                   (self.rid,)).fetchone()
                accepted = bool(write and before and before[0] == "dispatching" and after and after[0] == "accepted")
            # This exception happens after the real SQLite transaction committed.
            if accepted and not fired:
                fired = True
                raise polling.Crash()

        with patch.object(self.store, "tx", boundary), \
                patch("cutline.providers.json_body", return_value=initial) as post:
            with self.assertRaises(polling.Crash):
                worker.tick()
            self.assertEqual(post.call_count, 1)
        self.assertTrue(fired)
        with self.store.tx(False) as cx:
            self.assertEqual(tuple(cx.execute("SELECT state,request_id FROM steps WHERE run_id=?",
                                             (self.rid,)).fetchone()), ("accepted", polling.RECEIPT))
            saved = cx.execute("SELECT observation_json FROM legacy_video_poll_acceptance").fetchone()
            self.assertEqual(json.loads(saved[0]), initial)
        self.assert_retained()

    def test_initial_only_uri_survives_crash_immediately_after_acceptance_commit(self):
        self.crash_at_acceptance_commit(polling.result(uri=polling.URI))
        with patch("cutline.providers.json_body", side_effect=AssertionError("Restore before network")):
            self.worker(delay=0).serve(OneTick())
        self.assertEqual(self.cursor()["locator"], polling.URI)
        with patch("cutline.providers.json_body", side_effect=[polling.result("completed"),
                {"name": "files/original-video", "state": "ACTIVE"}]) as reads, \
                patch("cutline.providers.body", return_value=polling.BYTES) as download:
            for _ in range(4):
                self.worker(delay=0).tick()
            self.assertEqual(reads.call_count, 2)
            self.assertTrue(all(len(call.args) == 1 for call in reads.call_args_list))
            self.assertEqual(download.call_count, 1)
        self.assertEqual((self.directory/"shot-1.mp4").read_bytes(), polling.BYTES)
        self.assertEqual(self.store.view(self.rid)["state"], "review")
        self.assertEqual(self.cursor()["total_reads"], 3)
        self.assert_retained()

    def test_initial_inline_bytes_survive_acceptance_commit_crash_without_any_read(self):
        initial = polling.result("completed", data=base64.b64encode(polling.BYTES).decode())
        self.crash_at_acceptance_commit(initial)
        with patch("cutline.providers.json_body", side_effect=AssertionError("Use retained bytes")), \
                patch("cutline.providers.body", side_effect=AssertionError("No media download")):
            worker = self.worker(delay=0)
            worker.serve(OneTick())
            self.assertTrue(worker.tick())
            self.assertTrue(worker.tick())
        self.assertEqual((self.directory/"shot-1.mp4").read_bytes(), polling.BYTES)
        self.assertEqual(self.cursor()["total_reads"], 0)
        self.assertEqual(self.store.view(self.rid)["state"], "review")
        self.assert_retained()

    def test_initial_inline_write_crash_replays_private_journal_locally(self):
        initial = polling.result("completed", data=base64.b64encode(polling.BYTES).decode())
        with patch("cutline.providers.json_body", return_value=initial), \
                patch("cutline.legacy_polling.media.atomic", side_effect=polling.Crash()):
            with self.assertRaises(polling.Crash):
                self.worker(delay=0).tick()
        self.assertEqual(self.cursor()["phase"], "inline_pending")
        with patch("cutline.providers.json_body", side_effect=AssertionError("Initial bytes are retained")):
            worker = self.worker(delay=0)
            worker.serve(OneTick())
            worker.tick()
        self.assertEqual((self.directory/"shot-1.mp4").read_bytes(), polling.BYTES)
        self.assertEqual(self.cursor()["total_reads"], 0)
        self.assert_retained()

    def assert_bad_initial_retained(self, initial):
        with patch.object(self.adapter, "submit_with_observation", return_value=(polling.RECEIPT, initial)) as post, \
                patch("cutline.providers.json_body", side_effect=AssertionError("Do not retry malformed response")):
            worker = self.worker(delay=0)
            self.assertTrue(worker.tick())
            self.assertFalse(worker.tick())
            self.assertEqual(post.call_count, 1)
        self.assertEqual(self.store.view(self.rid)["state"], "hold")
        self.assert_retained()

    def test_invalid_initial_receipt_holds_original_receipt_and_reservation(self):
        self.assert_bad_initial_retained({"id": "different-operation", "status": "completed"})

    def test_unserializable_initial_retains_known_receipt_and_capture_error(self):
        initial = {"id": polling.RECEIPT, "bad": object()}
        self.assert_bad_initial_retained(initial)
        with self.store.tx(False) as cx:
            row = cx.execute("SELECT observation_json,capture_error FROM legacy_video_poll_acceptance").fetchone()
            self.assertEqual(tuple(row), (None, "INITIAL_OBSERVATION_UNAVAILABLE"))

    def test_oversized_initial_retains_known_receipt_without_large_journal(self):
        with patch("cutline.legacy_polling.MAX_OBSERVATION_BYTES", 32):
            self.assert_bad_initial_retained(polling.result(uri=polling.URI))
        with self.store.tx(False) as cx:
            self.assertIsNone(cx.execute("SELECT observation_json FROM legacy_video_poll_acceptance").fetchone()[0])

    def test_initial_observation_is_immutable_and_not_exposed_in_public_run(self):
        initial = polling.result(uri=polling.URI)
        initial["private_provider_field"] = "private-response-evidence"
        with patch("cutline.providers.json_body", return_value=initial):
            self.worker(delay=0).tick()
        for sql in ("DELETE FROM legacy_video_poll_acceptance",
                    "UPDATE legacy_video_poll_acceptance SET observation_json='{}'"):
            with self.assertRaises(sqlite3.IntegrityError), self.store.tx() as cx:
                cx.execute(sql)
        self.assertNotIn("private-response-evidence", json.dumps(self.store.view(self.rid)))
        self.assert_retained()

    def test_acceptance_write_failure_rolls_back_receipt_cursor_and_journal_together(self):
        worker = self.worker(delay=0)
        original = self.store.event

        def fail_event(cx, rid, stage, message):
            if message.startswith("Provider accepted"):
                raise polling.Crash()
            return original(cx, rid, stage, message)

        with patch.object(self.store, "event", fail_event), \
                patch("cutline.providers.json_body", return_value=polling.result(uri=polling.URI)):
            with self.assertRaises(polling.Crash):
                worker.tick()
        with self.store.tx(False) as cx:
            self.assertEqual(tuple(cx.execute("SELECT state,request_id FROM steps WHERE run_id=?",
                                             (self.rid,)).fetchone()), ("dispatching", None))
            self.assertEqual(cx.execute("SELECT count(*) FROM legacy_video_poll_cursor").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM legacy_video_poll_acceptance").fetchone()[0], 0)
        with patch("cutline.providers.json_body", side_effect=AssertionError("Unknown acceptance cannot be repurchased")):
            worker.serve(OneTick())
        self.assertEqual(self.store.view(self.rid)["state"], "hold")
        self.assertEqual(self.store.view(self.rid)["exposure"], 56)

    def test_sql_replace_cannot_reset_cursor_or_replace_initial_history(self):
        with patch("cutline.providers.json_body", return_value=polling.result(uri=polling.URI)):
            self.worker(delay=0).tick()
        for table in ("legacy_video_poll_version", "legacy_video_poll_cursor", "legacy_video_poll_acceptance"):
            with self.store.tx(False) as cx:
                self.assertEqual(cx.execute("PRAGMA recursive_triggers").fetchone()[0], 0)
                before = [tuple(row) for row in cx.execute("SELECT rowid,* FROM " + table)]
            for command in ("INSERT OR REPLACE", "REPLACE"):
                with self.subTest(table=table, command=command), \
                        self.assertRaisesRegex(sqlite3.IntegrityError, "history cannot be replaced"), self.store.tx() as cx:
                    cx.execute(command + " INTO " + table + " SELECT * FROM " + table)
            # The version singleton is itself INTEGER PRIMARY KEY / rowid. The
            # other two tables also need protection for distinct hidden rowids.
            with self.store.tx() as cx:
                columns = [row[1] for row in cx.execute("PRAGMA table_info(" + table + ")")]
                values = list(before[0])
            if not table.endswith("version"):
                values[1 + columns.index("receipt")] = "different-receipt"
                with self.subTest(table=table, command="rowid collision"), \
                        self.assertRaisesRegex(sqlite3.IntegrityError, "history cannot be replaced"), self.store.tx() as cx:
                    cx.execute("INSERT OR REPLACE INTO " + table + "(rowid," + ",".join(columns) + ") VALUES (" +
                               ",".join("?" for _ in values) + ")", values)
            with self.store.tx(False) as cx:
                self.assertEqual([tuple(row) for row in cx.execute("SELECT rowid,* FROM " + table)], before)
        self.assert_retained()


if __name__ == "__main__":
    unittest.main()

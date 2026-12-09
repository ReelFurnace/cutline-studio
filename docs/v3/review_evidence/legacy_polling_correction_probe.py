"""Independent frozen-tree probes; all databases and provider replies are fixtures.

Run from the repository: PYTHONPATH=tests:. python this_file.py -v
This checks desired invariants after the acceptance-journal correction. It does
not assert the old failure as success, and does not replace media qualification.
"""
import base64
from contextlib import contextmanager
import json
import sqlite3
import unittest
from unittest.mock import patch

from cutline import media, providers
from cutline.db import Conflict
from cutline.engine import Engine
from cutline.legacy_polling import READ_LIMITS
from cutline.provider_settings import save_settings
import test_legacy_cooperative_polling as polling
import test_run_actions as actions


class OneTick:
    def __init__(self):
        self.calls = 0

    def is_set(self):
        self.calls += 1
        return self.calls > 1

    def wait(self, seconds):
        pass


class PollingCorrectionBoundary(unittest.TestCase):
    def case(self, cls=polling.CooperativePolling):
        case = cls()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def full_run_acceptance_crash(self, *, inline):
        """Exercise unmodified Engine.run and real pinned-settings resolution."""
        case = self.case(actions.RunActions)
        status, body = case.call("/api/runs", case.payload())
        self.assertEqual(status, 201, body)
        rid, store = body["id"], case.store()
        directory = store.root / rid
        directory.mkdir()
        (directory / "preflight.mp4").write_bytes(b"offline preflight placeholder")
        manifest = [{"beat": i, "frames": 90, "seconds": 3, "text": text,
                     "prompt": prompt, "model": providers.VIDEO_MODEL, "ceiling": 24}
                    for i, (text, prompt) in enumerate(media.FIXTURE, 1)]
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state='running',manifest=? WHERE id=?",
                       (json.dumps(manifest), rid))
            pins = tuple(cx.execute("SELECT provider_key_version,provider_models FROM runs WHERE id=?",
                                    (rid,)).fetchone())
        stages = [("script", 0, "script.json", "gemini", 10)]
        stages.extend((f"narration {i}", i, f"voice-{i}.wav", "gemini", 10) for i in range(1, 5))
        stages.extend((f"shot {i}", 10+i, f"shot-{i}.mp4", providers.VIDEO_PROVIDER, 24)
                      for i in range(1, 5))
        for name, ordinal, filename, provider, ceiling in stages:
            store.step(rid, name, ordinal, provider, ceiling)
            if name == "shot 1":
                continue
            store.dispatch(rid, name)
            (directory / filename).write_text(json.dumps(media.FIXTURE) if name == "script"
                                              else "already owned fixture output")
            store.transition(rid, name, "done", artifact=filename)
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state='queued' WHERE id=?", (rid,))
        worker = Engine(store, poll_delay=0)
        original_tx, fired = store.tx, False

        @contextmanager
        def after_commit(write=True, **kwargs):
            nonlocal fired
            with original_tx(write, **kwargs) as cx:
                before = cx.execute("SELECT state FROM steps WHERE run_id=? AND name='shot 1'",
                                    (rid,)).fetchone()[0]
                yield cx
                after = cx.execute("SELECT state FROM steps WHERE run_id=? AND name='shot 1'",
                                   (rid,)).fetchone()[0]
                accepted = write and before == "dispatching" and after == "accepted"
            if accepted and not fired:
                fired = True
                raise polling.Crash()

        initial = (polling.result("completed", data=base64.b64encode(polling.BYTES).decode())
                   if inline else polling.result(uri=polling.URI))
        with patch("socket.socket", side_effect=AssertionError("No provider networking")), \
                patch("cutline.engine.shutil.which", return_value="offline fixture"), \
                patch("cutline.media.checked_clip"), patch("cutline.media.verify"), \
                patch("cutline.media.render", side_effect=lambda path, *_: path.write_bytes(b"offline export")):
            with patch.object(store, "tx", after_commit), \
                    patch("cutline.providers.json_body", return_value=initial) as submit:
                with self.assertRaises(polling.Crash):
                    worker.tick()
                self.assertEqual(submit.call_count, 1)
                self.assertEqual(submit.call_args.args[2]["x-goog-api-key"],
                                 "offline-not-a-real-provider-key")
            self.assertTrue(fired)
            with store.tx() as cx:
                self.assertEqual(tuple(cx.execute("SELECT state,request_id FROM steps WHERE run_id=? AND name='shot 1'",
                                                  (rid,)).fetchone()), ("accepted", polling.RECEIPT))
                self.assertEqual(cx.execute("SELECT count(*) FROM legacy_video_poll_acceptance").fetchone()[0], 1)
                # A newly saved current key must not replace this run's original pin.
                save_settings(cx, {"enabled": True, "key": "new-fixture-key-must-not-be-borrowed"})
            with patch("cutline.providers.json_body", side_effect=AssertionError("Restore before reads")), \
                    patch("cutline.providers.body", side_effect=AssertionError("Restore before downloads")):
                Engine(store, poll_delay=0).serve(OneTick())
            replies = [] if inline else [polling.result("completed"),
                                        {"name": "files/original-video", "state": "ACTIVE"}]
            with patch("cutline.providers.json_body", side_effect=replies) as reads, \
                    patch("cutline.providers.body", return_value=polling.BYTES) as download:
                restarted = Engine(store, poll_delay=0)
                for _ in range(5):
                    if store.view(rid)["state"] != "queued":
                        break
                    self.assertTrue(restarted.tick())
                self.assertEqual(reads.call_count, 0 if inline else 2)
                self.assertEqual(download.call_count, 0 if inline else 1)
                for call in reads.call_args_list:
                    self.assertEqual(len(call.args), 1)  # All are reads, never another POST.
                    self.assertEqual(call.kwargs["headers"]["x-goog-api-key"],
                                     "offline-not-a-real-provider-key")
        self.assertEqual(store.view(rid)["state"], "review")
        self.assertEqual((directory / "shot-1.mp4").read_bytes(), polling.BYTES)
        with store.tx(False) as cx:
            self.assertEqual(tuple(cx.execute("SELECT provider_key_version,provider_models FROM runs WHERE id=?",
                                              (rid,)).fetchone()), pins)
            self.assertEqual(tuple(cx.execute("SELECT count(*),sum(ceiling) FROM budget_records WHERE run_id=?",
                                              (rid,)).fetchone()), (9, 146))
            self.assertEqual(cx.execute("SELECT request_id FROM steps WHERE run_id=? AND name='shot 1'",
                                        (rid,)).fetchone()[0], polling.RECEIPT)
        self.assertEqual(store.view(rid)["exposure"], 146)

    def test_real_run_initial_uri_recovery_retains_original_pin_and_one_purchase(self):
        self.full_run_acceptance_crash(inline=False)

    def test_real_run_initial_inline_recovery_needs_no_provider_read(self):
        self.full_run_acceptance_crash(inline=True)

    def test_hidden_rowid_alias_replacements_cannot_reset_saved_history(self):
        case = self.case()
        engine = case.worker(delay=0)
        with patch("cutline.providers.json_body", return_value=polling.result(uri=polling.URI)):
            self.assertTrue(engine.tick())
            self.assertTrue(engine.tick())
        self.assertEqual(case.cursor()["total_reads"], 1)
        for table in ("legacy_video_poll_version", "legacy_video_poll_cursor", "legacy_video_poll_acceptance"):
            with case.store.tx(False) as cx:
                self.assertEqual(cx.execute("PRAGMA recursive_triggers").fetchone()[0], 0)
                columns = [row[1] for row in cx.execute("PRAGMA table_info(" + table + ")")]
                saved = [tuple(row) for row in cx.execute("SELECT rowid,* FROM " + table)]
            for alias in ("rowid", "_rowid_", "oid"):
                for command in ("REPLACE", "INSERT OR REPLACE"):
                    values = list(saved[0])
                    if table.endswith("cursor") or table.endswith("acceptance"):
                        values[1+columns.index("receipt")] = "attempted-substitute-receipt"
                    if table.endswith("cursor"):
                        values[1+columns.index("total_reads")] = 0
                        values[1+columns.index("poll_count")] = 0
                    with self.subTest(table=table, alias=alias, command=command), \
                            self.assertRaisesRegex(sqlite3.IntegrityError, "history cannot be replaced"), \
                            case.store.tx() as cx:
                        cx.execute(command + " INTO " + table + "(" + alias + "," + ",".join(columns)
                                   + ") VALUES (" + ",".join("?" for _ in values) + ")", values)
            with case.store.tx(False) as cx:
                self.assertEqual([tuple(row) for row in cx.execute("SELECT rowid,* FROM " + table)], saved)
        case.assert_retained()

    def test_exact_read_limits_and_actual_resume_retain_lifetime_receipt_and_money(self):
        for operation, limit in READ_LIMITS.items():
            with self.subTest(operation=operation):
                case = self.case()
                case.accepted()
                engine = case.worker(delay=0)
                row = engine.recovery.ensure(case.rid, "shot 1", polling.RECEIPT)
                if operation != "poll":
                    engine.recovery.update(row, phase=operation, locator=polling.URI, immediate=True)
                target = "cutline.providers.body" if operation == "download" else "cutline.providers.json_body"
                arguments = ({"side_effect": providers.ReadPending()} if operation == "download"
                             else {"return_value": {"state": "PROCESSING"} if operation == "file" else polling.result()})
                with patch(target, **arguments) as reads:
                    for _ in range(limit+1):
                        self.assertTrue(engine.tick())
                    self.assertEqual(reads.call_count, limit)
                self.assertEqual(case.store.view(case.rid)["state"], "hold")
                case.store.resume(case.rid)
                row = case.cursor()
                self.assertEqual((row["window"], row["total_reads"], row["deadline"]), (2, limit, 0))
                self.assertEqual(row[operation+"_count"], 0)
                case.assert_retained()

    def test_missing_insert_guard_rolls_back_resume_before_changing_saved_window(self):
        case = self.case()
        case.accepted()
        engine = case.worker()
        engine.recovery.ensure(case.rid, "shot 1", polling.RECEIPT)
        with case.store.tx() as cx:
            cx.execute("UPDATE runs SET state='hold' WHERE id=?", (case.rid,))
            cx.execute("DROP TRIGGER legacy_video_poll_cursor_no_replace")
        with self.assertRaises(Conflict):
            case.store.resume(case.rid)
        self.assertEqual(case.store.view(case.rid)["state"], "hold")
        self.assertEqual(engine.recovery.get(case.rid, "shot 1", polling.RECEIPT)["window"], 1)
        case.assert_retained()


if __name__ == "__main__":
    unittest.main()

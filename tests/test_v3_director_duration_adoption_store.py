"""Unwired storage tests with disposable data, no real account or provider."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from cutline.db import Store
from cutline.v3.director_duration_adoption import (
    COMMAND_SCHEMA, DurationAdoptionError, DurationAdoptionEvidence, DurationAdoptionPins, confirmation_digest,
)
from cutline.v3.director_duration_adoption_store import DirectorDurationAdoptionStore
from cutline.v3.duration_intent import DurationIntent
from cutline.v3.execution import TrustedScope
from cutline.v3.store import V3Store


class DirectorDurationAdoptionStorage(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.legacy = Store(Path(self.tmp.name).resolve() / "workspace")
        self.scope = TrustedScope("owner", "default")
        self.store = V3Store(self.legacy, self.scope)
        self.evidence = DurationAdoptionEvidence(
            self.scope, DurationIntent(None, None), 1800, 870, 900,
            "1" * 64, "2" * 64, "3" * 64, "4" * 64, "5" * 64, "6" * 64,
            DurationAdoptionPins("7" * 64, "8" * 64, "9" * 64, "a" * 64))
        self.command = {"schema_version": COMMAND_SCHEMA, "request_id": "2" * 32, "draft_revision_id": "3" * 32,
                        "confirmation_sha256": confirmation_digest(self.scope, "3" * 32, self.evidence),
                        "confirmed_use_proposed_length": True}
        self.repo = DirectorDurationAdoptionStore(self.store, owner_offline_eligible=True, clock=lambda: 1000)

    def schema(self):
        with self.legacy.tx(False) as cx:
            return cx.execute("SELECT name FROM sqlite_master WHERE name GLOB 'v3_duration_adoption_*'").fetchall()

    def protected(self):
        with self.legacy.tx(False) as cx:
            names = [item["name"] for item in cx.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                "AND (name IN ('runs','steps','budget_records','all_exposure','account_suggestion_spend') "
                "OR (name GLOB 'v3_*' AND name NOT GLOB 'v3_duration_adoption_*')) ORDER BY name")]
            for name in names:
                self.assertRegex(name, r"^[a-z0-9_]+$")
            return {n: sorted((tuple(r) for r in cx.execute(f'SELECT * FROM "{n}"')), key=repr) for n in names}

    def refused(self, code, call, *args):
        with self.assertRaises(DurationAdoptionError) as caught:
            call(*args)
        self.assertEqual(caught.exception.code, code)

    def test_read_invalid_and_ineligible_calls_do_not_install_schema(self):
        self.refused("ADOPTION_UNAVAILABLE", DirectorDurationAdoptionStore, self.store)
        self.assertIsNone(self.repo.read(self.command["request_id"]))
        self.refused("ADOPTION_COMMAND", self.repo.adopt, {**self.command, "response": "not retained"}, self.evidence)
        self.refused("ADOPTION_STALE", self.repo.adopt, self.command,
                     replace(self.evidence, supplied_response_sha256="f" * 64))
        unavailable = DirectorDurationAdoptionStore(self.store, owner_offline_eligible=True, clock=lambda: 0)
        self.refused("ADOPTION_STORAGE_HELD", unavailable.adopt, self.command, self.evidence)
        self.assertEqual(self.schema(), [])

    def test_exact_replay_after_restart_and_cutoff_preserves_receipt_and_other_rows(self):
        before = self.protected()
        first = self.repo.adopt(self.command, self.evidence)
        self.assertFalse(first["replayed"])
        r = first["receipt"]
        self.assertIsNone(r["binding"]["original_intent"]["preferred_frames"])
        self.assertEqual((r["adopted_preferred_frames"], r["binding"]["planned_frames"]), (870, 900))
        self.assertFalse(r["import_started"])
        self.assertFalse(r["provider_dispatch_authorized"])
        self.assertEqual(r["freshness_ends_at"], 1900)
        restarted_store = V3Store(Store(self.legacy.root, require_existing=True), self.scope, initialize=False)
        restarted = DirectorDurationAdoptionStore(restarted_store, owner_offline_eligible=True, clock=lambda: 2500)
        self.assertEqual(restarted.adopt(self.command), {**first, "replayed": True})
        self.assertEqual(restarted.read(self.command["request_id"]), {k: v for k, v in first.items() if k != "replayed"})
        self.refused("ADOPTION_REPLAY_CONFLICT", restarted.adopt,
                     {**self.command, "confirmation_sha256": "f" * 64})
        self.assertEqual(self.protected(), before)

    def test_competing_commands_adopt_only_once(self):
        def submit(packet):
            try:
                return self.repo.adopt(packet, self.evidence)
            except DurationAdoptionError as err:
                return err.code
        with ThreadPoolExecutor(max_workers=2) as workers:
            values = list(workers.map(submit, (self.command, {**self.command, "request_id": "4" * 32})))
        self.assertEqual(len([v for v in values if isinstance(v, dict)]), 1, values)
        self.assertIn("ADOPTION_DRAFT_USED", values)
        with self.legacy.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_duration_adoption_receipts").fetchone()[0], 1)

    def test_replace_and_unsupported_schema_fail_closed(self):
        self.repo.adopt(self.command, self.evidence)
        table = "v3_duration_adoption_receipts"
        with self.assertRaises(sqlite3.IntegrityError):
            with self.legacy.tx() as cx:
                cx.execute(f"INSERT OR REPLACE INTO {table} SELECT * FROM {table}")
        with self.legacy.tx() as cx:
            cx.execute(f"DROP TRIGGER {table}_no_replace")
        self.refused("ADOPTION_STORAGE_HELD", self.repo.read, self.command["request_id"])

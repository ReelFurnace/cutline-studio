"""#84 actual WSGI/member proof; no route installed by the Studio."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.google_accounts import SESSION_COOKIE, _sha
from cutline.server import Studio
from cutline.v3.api import API_VERSION, APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.costing import BudgetLedger
from cutline.v3.duration_intent import VERSION
from cutline.v3.duration_preview import PATH, FloorPreviewStore
from cutline.v3.duration_preview_wsgi import FIXTURE_BYTES, FIXTURE_DB, FIXTURE_MARKER, FloorPreviewWSGI
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.registry import offline_profiles
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from cutline.workspaces import COOKIE
from historical_v3_reader import predecessor_modules
import sys
from test_v3_costing import quote, reserve
from tools.v3_render_fixture import fixture_manifest


def proposal(*, token="first", length=1845, floor=1830, preferred=900):
    lengths = (420, 390, 360, 345, length - 1515)
    sources = [{"id": f"motion_{index}", "mode": "text_to_video", "duration_frames": 450,
                "prompt": f"Distinct moving source fixture number {index}."} for index in range(5)]
    placements, start = [], 0
    for index, duration in enumerate(lengths):
        placements.append({"id": f"slot_{index}", "source_id": sources[index]["id"], "start_frame": start,
                           "source_in_frame": 15, "duration_frames": duration})
        start += duration
    return {"api_version": API_VERSION, "request_id": token,
            "duration_intent": {"schema_version": VERSION, "minimum_frames": floor, "preferred_frames": preferred},
            "candidate": {"sources": sources, "placements": placements}}


def footprint(root):
    # Atime is not examined. The fixture never claims a native VFS/no-WAL guarantee.
    result = {}
    for path in (root, *sorted(root.rglob("*"))):
        data = path.lstat()
        if path.is_symlink():
            content = os.readlink(path)
        else:
            content = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        result[str(path.relative_to(root))] = (data.st_ino, data.st_mtime_ns, content)
    return result


def sql_bytes(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as cx:
        return tuple(cx.iterdump())


class FloorPreviewWSGITests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        settings = patch.dict("os.environ", {"CUTLINE_GOOGLE_CLIENT_ID": "fixture.apps.googleusercontent.com",
            "CUTLINE_GOOGLE_CLIENT_SECRET": "synthetic-not-a-provider-secret", "CUTLINE_GOOGLE_OWNER_SUB": "fixture-owner",
            "CUTLINE_PUBLIC_ORIGIN": "https://fixture.invalid", "CUTLINE_PUBLIC_SIGNUP": "1", "CUTLINE_V3_OFFLINE": "1"}, clear=True)
        settings.start()
        self.addCleanup(settings.stop)
        network = patch("socket.socket", side_effect=AssertionError("No network in this duration test."))
        self.network = network.start()
        self.addCleanup(network.stop)
        self.root_store = Store(self.home / "studio")
        self.studio = Studio(self.root_store, "")
        self.now = 1000
        self.studio.accounts.clock = lambda: self.now
        self.member, self.other, self.cold = (letter * 32 for letter in ("a", "b", "c"))
        self.tokens = dict(zip((self.member, self.other, self.cold), (letter * 43 for letter in ("m", "n", "p")), strict=True))
        with self.root_store.tx() as cx:
            for member, token in self.tokens.items():
                cx.execute("INSERT INTO account_member VALUES(?,?,?)", (member, "synthetic-" + member, 100))
                cx.execute("INSERT INTO account_member_session VALUES(?,?,?,?,?)",
                           (_sha(token), member, self.studio.accounts._identity, 100, 1500))
        self.catalog = self.studio.tenants.workspaces(self.member)
        settings_value = {"name": "Fixture", "brief": "Existing synthetic workspace", "voice": "Kore", "cap": 550}
        self.catalog.store("default").save_workspace(settings_value)
        self.workspace = self.catalog.create("Measured test workspace")
        self.named = self.catalog.store(self.workspace)
        self.foreign = self.studio.tenants.workspaces(self.other).store("default")
        self.foreign.save_workspace(settings_value)
        self.scope = TrustedScope(self.member, self.workspace)
        self.graph = V3Store(self.named, self.scope)
        self.api = V3API(self.named, self.scope, enabled=True)
        old_source = fixture_manifest(2)
        old_source["duration_policy"].update(minimum_frames=450, target_frames=720, maximum_frames=900)
        self.legacy_plan = self.api.preview({"api_version": API_VERSION, "mode": "offline", "manifest": old_source})
        self.original = compile_execution(canonical(old_source), capabilities=offline_profiles(), scope=self.scope).revision
        self.original_run = self.graph.create(self.original, request_id="existing-fixture-run")
        self.legacy = self.named.create("Existing local legacy fixture", "Kore", "fixture", 0)
        self.ledger = BudgetLedger(self.named, self.member + "/" + self.workspace)
        amount = replace(quote(scope=self.member + "/" + self.workspace, run=self.original_run, amount=170000),
                         revision_id=self.original.revision_id, request_digest=self.original.digest)
        reserve(self.ledger, amount, "original-fixture-attempt")
        self.assertTrue(self.ledger.mark_dispatching("original-fixture-attempt"))
        self.ledger.record_outcome("original-fixture-attempt", state="uncertain", receipt_ref="retained-fake-receipt")
        with self.named.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='hold' WHERE id=?", (self.original_run,))
            cx.execute("INSERT INTO cutline_provider_versions(id,ciphertext) VALUES (?,?)",
                       ("fixture-pin-1", "opaque-fixture-marker-not-a-key"))
        AssetStore(self.graph).private_directory("work")
        native_lock = self.named.root / "v3-worker.lock"
        native_lock.touch()
        self.authority_paths = tuple(sorted(self.home.rglob("studio.sqlite3")))
        for path in self.authority_paths:
            self.mode(path, "DELETE")
        (self.home / FIXTURE_MARKER).write_bytes(FIXTURE_BYTES)
        self.preview_db = self.home / FIXTURE_DB
        FloorPreviewStore.provision_fixture(self.preview_db)
        self.app = self.reopen()

    @staticmethod
    def mode(db, value):
        with closing(sqlite3.connect(db)) as cx:
            observed = cx.execute("PRAGMA journal_mode=" + value).fetchone()[0]
            if observed != value.lower():
                raise AssertionError("Fixture journal mode was not established.")

    def reopen(self, *, enabled=True):
        return FloorPreviewWSGI(self.studio, accounts=self.studio.accounts, root=self.home, enabled=enabled)

    def call(self, *, data=None, raw=None, lookup=None, app=None, member=None, workspace=None, headers=None):
        member = self.member if member is None else member
        workspace = self.workspace if workspace is None else workspace
        method = "GET" if lookup is not None else "POST"
        raw = canonical(proposal() if data is None else data).encode("utf-8") if raw is None else raw
        cookie = SESSION_COOKIE + "=" + self.tokens[member]
        if workspace != "default":
            cookie += "; " + COOKIE + "=" + workspace
        e = {"PATH_INFO": PATH + ("/" + lookup if lookup is not None else ""), "REQUEST_METHOD": method,
             "HTTP_ORIGIN": self.studio.accounts.origin, "HTTP_X_CUTLINE_INTENT": "studio",
             "HTTP_COOKIE": cookie, "HTTP_X_CUTLINE_WORKSPACE": member + "/" + workspace,
             "QUERY_STRING": "", "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(raw)),
             "wsgi.input": BytesIO(raw)}
        e.update(headers or {})
        meta = []
        payload = b"".join((app or self.app)(e, lambda status, fields: meta.extend((int(status[:3]), dict(fields)))))
        self.assertEqual(meta[1]["Cache-Control"], "no-store")
        return meta[0], json.loads(payload), payload

    def retained(self):
        return ({path: sql_bytes(path) for path in self.authority_paths}, footprint(self.root_store.root))

    def test_cut_only_preview_pins_minimum_and_source_frames_without_run_or_spend(self):
        before = self.retained()
        with (
            patch.object(self.studio.tenants, "workspaces", side_effect=AssertionError("Tenant initialization")),
            patch.object(Store, "__init__", side_effect=AssertionError("Existing scope only")),
            patch.object(V3Store, "create", side_effect=AssertionError("No execution")),
            patch.object(BudgetLedger, "reserve", side_effect=AssertionError("No new reserve")),
        ):
            status, output, raw = self.call()
            self.assertEqual(status, 200, output)
            self.assertEqual(output["duration"], {"timebase_fps": 30, "planned_frames": 1845,
                "planned_source_frames": 2250, "shortfall_frames": 0,
                "planned_frames_in_legacy_range": False, "measured": False})
            self.assertEqual(output["request"]["duration_intent"]["preferred_frames"], 900)
            self.assertIsNone(output["policy"]["credential_version"])
            self.assertIsNone(output["policy"]["tariff_revision"])
            self.assertTrue(all(output[key] is False for key in ("executable", "provider_dispatch_authorized",
                                                                 "production_qualified")))
            self.assertEqual(self.call(lookup=output["preview_id"]), (200, output, raw))
            status, short, _ = self.call(data=proposal(token="shortfall", length=1829))
            self.assertEqual((status, short["duration"]["shortfall_frames"]), (200, 1))
        self.assertEqual(self.retained(), before)
        self.assertEqual(self.graph.load_revision(self.original_run), self.original)
        with self.named.tx(False) as cx:
            archived = cx.execute("SELECT state,receipt_ref,credential_version FROM v3_spend_reservations "
                                  "WHERE attempt_id='original-fixture-attempt'").fetchone()
        self.assertEqual(tuple(archived), ("uncertain", "retained-fake-receipt", "fixture-pin-1"))
        self.assertNotIn("opaque-fixture-marker-not-a-key", raw.decode())
        with self.assertRaises(APIError) as blocked:
            self.api.admit({"api_version": API_VERSION, "plan_id": output["preview_id"],
                            "request_id": "no-floor-admission", "confirmed_offline": True})
        self.assertEqual(blocked.exception.code, "REQUEST_ID")
        self.assertEqual(self.retained(), before)
        self.network.assert_not_called()

    def test_restart_concurrent_lost_response_replay_and_changed_input_conflict(self):
        before = self.retained()
        with ThreadPoolExecutor(max_workers=4) as jobs:
            responses = list(jobs.map(lambda _: self.call(app=self.reopen()), range(4)))
        self.assertEqual({entry[0] for entry in responses}, {200})
        self.assertEqual(len({entry[2] for entry in responses}), 1)
        original = responses[0]
        with patch("cutline.v3.duration_preview.prepare", side_effect=AssertionError("Do not interpret under a newer policy.")):
            self.assertEqual(self.call(app=self.reopen()), original)
            code, issue, _ = self.call(app=self.reopen(), data=proposal(preferred=1110))
        self.assertEqual((code, issue["code"]), (409, "FLOOR_PREVIEW_REPLAY_CONFLICT"))
        with closing(sqlite3.connect(self.preview_db)) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM floor_previews").fetchone()[0], 1)
        self.assertEqual(self.retained(), before)
        self.network.assert_not_called()

    def test_explicit_preview_identity_and_rows_are_immutable(self):
        saved = self.call()
        self.assertEqual(saved[0], 200, saved[1])
        preview = saved[1]["preview_id"]
        with closing(sqlite3.connect(self.preview_db)) as cx:
            prior = cx.execute("SELECT * FROM floor_previews WHERE id=?", (preview,)).fetchone()
            self.assertIsNotNone(prior)
            self.assertEqual(prior[0], preview)
            for name in ("rowid", "_rowid_", "oid"):
                with self.subTest(name=name), self.assertRaisesRegex(sqlite3.OperationalError, "no such column"):
                    cx.execute(f"SELECT {name} FROM floor_previews WHERE id=?", (preview,))
            for statement, args in (
                ("UPDATE floor_previews SET id=? WHERE id=?", ("another-explicit-id", preview)),
                ("UPDATE floor_previews SET request_id=? WHERE id=?", ("different-request-key", preview)),
                ("DELETE FROM floor_previews WHERE id=?", (preview,)),
                ("INSERT OR REPLACE INTO floor_previews VALUES (?,?,?,?,?,?,?)", prior),
                ("INSERT OR REPLACE INTO floor_previews VALUES (?,?,?,?,?,?,?)",
                 ("floor_preview_" + "e" * 32, *prior[1:])),
            ):
                with self.subTest(statement=statement, identity=args[0]), self.assertRaisesRegex(
                        sqlite3.IntegrityError, "immutable"):
                    cx.execute(statement, args)
            self.assertEqual(cx.execute("SELECT * FROM floor_previews").fetchall(), [prior])
            cx.commit()
        self.assertEqual(self.call(app=self.reopen(), lookup=preview), saved)
        self.assertEqual(self.call(app=self.reopen()), saved)
        self.network.assert_not_called()

    def test_integrity_hold_cannot_be_replayed_as_a_good_preview(self):
        status, original, _ = self.call()
        self.assertEqual(status, 200, original)
        forged_id = "floor_preview_" + "f" * 32
        # Do not disable immutable triggers. Insert a separate bad archive
        # witness, then prove it is not returned or rewritten by the reader.
        with closing(sqlite3.connect(self.preview_db)) as cx:
            cx.execute("INSERT INTO floor_previews VALUES (?,?,?,?,?,?,?)",
                (forged_id, self.member, self.workspace, "bad", "a" * 64, "{}", "b" * 64))
            cx.commit()
        before = sql_bytes(self.preview_db)
        response = self.call(lookup=forged_id)
        self.assertEqual((response[0], response[1]["code"]), (503, "FLOOR_PREVIEW_HELD"))
        self.assertEqual(sql_bytes(self.preview_db), before)
        self.assertEqual(self.call(lookup=original["preview_id"])[1], original)

    def test_rejected_envelopes_do_not_open_sqlite_or_bootstrap_cold_member(self):
        before = footprint(self.home)
        maximum = proposal()
        maximum["duration_intent"]["maximum_frames"] = 1800
        cold = {"member": self.cold, "workspace": "default"}
        with patch("sqlite3.connect", side_effect=AssertionError("Malformed/unauthorized request touched SQLite.")):
            for changes, expected in (
                ({"headers": {"HTTP_ORIGIN": "https://bad.invalid"}}, 403),
                ({"headers": {"HTTP_X_CUTLINE_INTENT": ""}}, 403),
                ({"headers": {"HTTP_COOKIE": ""}}, 401),
                ({"data": maximum}, 400),
                ({"raw": b'{"api_version":"left","api_version":"right"}'}, 400),
                ({"headers": {"CONTENT_LENGTH": "32769"}}, 400),
                ({"app": self.reopen(enabled=False)}, 404),
            ):
                self.assertEqual(self.call(**cold, **changes)[0], expected)
        self.assertEqual(footprint(self.home), before)
        self.assertFalse((self.root_store.root / "members" / self.cold).exists())

    def test_scopes_existing_only_revocation_and_wal_fail_closed(self):
        status, original, _ = self.call()
        self.assertEqual(status, 200, original)
        preview = original["preview_id"]
        before = footprint(self.home)
        opens = []
        real_connect = sqlite3.connect

        def traced(database, *args, **kwargs):
            opens.append(database)
            return real_connect(database, *args, **kwargs)

        with patch("sqlite3.connect", side_effect=traced):
            self.assertEqual(self.call(member=self.cold, workspace="default")[0], 404)
            self.assertEqual(opens, [self.root_store.db.as_uri() + "?mode=ro"])
            opens.clear()
            self.assertEqual(self.call(lookup=preview, member=self.other, workspace="default")[0], 404)
            self.assertEqual(self.call(lookup=preview, workspace="default")[0], 404)
            self.assertEqual(self.call(headers={"HTTP_X_CUTLINE_WORKSPACE": self.other + "/default"})[0], 409)
        self.assertEqual(footprint(self.home), before)
        self.now = 1500
        self.assertEqual(self.call(lookup=preview)[0], 401)
        self.now = 1000
        with closing(real_connect(self.root_store.db)) as cx:
            cx.execute("DELETE FROM account_member_session WHERE token_hash=?", (_sha(self.tokens[self.member]),))
            cx.commit()
        self.assertEqual(self.call(lookup=preview)[0], 401)
        self.mode(self.root_store.db, "WAL")
        before_wal = footprint(self.home)
        with patch("sqlite3.connect", side_effect=AssertionError("Must refuse WAL before opening it.")):
            self.assertEqual(self.call()[1]["code"], "FLOOR_PREVIEW_STORAGE_UNQUALIFIED")
        self.assertEqual(footprint(self.home), before_wal)

    def test_active_named_workspace_wal_is_not_opened_or_changed(self):
        self.mode(self.named.db, "WAL")
        with closing(sqlite3.connect(self.named.db)) as keeper:
            keeper.execute("CREATE TABLE isolated_wal_fixture (value INTEGER)")
            keeper.commit()
            before = footprint(self.home)
            self.assertTrue(Path(str(self.named.db) + "-wal").exists())
            self.assertTrue(Path(str(self.named.db) + "-shm").exists())
            real_connect = sqlite3.connect
            calls = []
            allowed = [self.root_store.db.as_uri() + "?mode=ro", self.catalog.root.db.as_uri() + "?mode=ro"]

            def guard(database, *args, **kwargs):
                calls.append(database)
                self.assertIn(database, allowed, "The WAL workspace and preview database must not be opened.")
                self.assertIs(kwargs.get("uri"), True)
                return real_connect(database, *args, **kwargs)

            with patch("sqlite3.connect", side_effect=guard):
                status, response, _ = self.call()
                self.assertEqual((status, response["code"]), (503, "FLOOR_PREVIEW_STORAGE_UNQUALIFIED"))
            self.assertEqual(calls, allowed)
            self.assertEqual(footprint(self.home), before)

    def test_bad_placements_and_client_authority_fail_without_saving(self):
        before = self.retained()
        for change, reason in (
            (lambda x: x["candidate"]["placements"][1].update(start_frame=421), "FLOOR_PREVIEW_COVERAGE"),
            (lambda x: x["candidate"]["placements"][0].update(source_in_frame=31), "FLOOR_PREVIEW_TRIM"),
            (lambda x: x["candidate"]["sources"][0].update(duration_frames=451), "FLOOR_PREVIEW_CLIP_PROFILE"),
            (lambda x: x["candidate"]["placements"][1].update(source_id="motion_0"), "FLOOR_PREVIEW_BINDING"),
            (lambda x: x["candidate"]["sources"][0].update(provider_model="client-grant"), "FLOOR_PREVIEW_FIELDS"),
        ):
            candidate = proposal()
            change(candidate)
            status, issue, _ = self.call(data=candidate)
            self.assertEqual((status, issue["code"]), (422, reason))
        with closing(sqlite3.connect(self.preview_db)) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM floor_previews").fetchone()[0], 0)
        self.assertEqual(self.retained(), before)

    def test_predecessor_worker_keeps_original_hold_and_never_sees_preview(self):
        self.assertEqual(self.call()[0], 200)
        before = self.retained()
        saved_preview = sql_bytes(self.preview_db)
        self.assertFalse(Worker(self.graph, handlers={}).tick())
        with predecessor_modules(self) as (old_api, old_integration):
            old_scope = old_integration.TrustedScope(self.member, self.workspace)
            graph = old_api.V3Store(self.named, old_scope)
            worker = sys.modules["cutline.v3.worker"].Worker(graph, handlers={})
            self.assertEqual(graph.load_revision(self.original_run).to_dict(), self.original.to_dict())
            self.assertFalse(worker.tick())
        self.assertEqual(self.retained(), before)
        self.assertEqual(sql_bytes(self.preview_db), saved_preview)
        self.network.assert_not_called()

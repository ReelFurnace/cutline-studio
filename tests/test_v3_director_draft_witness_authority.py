"""Disposable in-process WSGI proof, not an app route or live OAuth test."""
import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http import HTTPStatus
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.google_accounts import GoogleAccounts, SESSION_COOKIE
from cutline.v3.api import APIError, API_VERSION, read_wsgi_json
from cutline.v3.director_draft_witness import (
    COMMAND_VERSION, DraftWitnessError, DraftWitnessEvidence, VerifiedDraftHead,
    compile_draft_witness, draft_evidence_digest,
)
from cutline.v3.director_duration_proposal import preview
from cutline.v3.director_journal import _pins
from cutline.v3.duration_intent import DurationIntent
from cutline.v3.execution import TrustedScope, canonical, compile_execution, digest_json
from cutline.v3.registry import offline_profiles
from cutline.v3.store import V3Store
from cutline.workspaces import COOKIE as WORKSPACE_COOKIE, Workspaces

_PATH = "/__fixture/director/freeze"
_ORIGIN = "https://studio.invalid"
_SCOPE = TrustedScope("owner", "default")
_DRAFT = "a" * 32
_HEADERS = {"Content-Type": "application/json", "Cache-Control": "private, no-store"}


def _deny_network(*_args, **_kwargs):
    raise AssertionError("Synthetic Freeze fixture cannot contact a network")


class _FixtureFreeze:
    """The adapter exists only in this test file and accepts no raw proposal data."""
    def __init__(self, root, catalog, store, accounts, evidence, *, before_writer=lambda: None):
        self.root, self.catalog, self.store, self.accounts = root, catalog, store, accounts
        self.evidence, self.before_writer = evidence, before_writer

    def _select(self, cx):
        selected = cx.execute("SELECT ref FROM fixture_freeze_current WHERE singleton=1").fetchone()
        if selected is None or selected["ref"] not in self.evidence:
            raise APIError(409, "FIXTURE_EVIDENCE", "The exact fixture source is unavailable.")
        return selected["ref"]

    def _history(self, cx):
        rows = cx.execute("SELECT * FROM fixture_freeze_witness ORDER BY generation LIMIT 9").fetchall()
        if len(rows) > 8:
            raise APIError(409, "FIXTURE_EVIDENCE", "Unsupported fixture history.")
        head, history = None, {}
        for index, row in enumerate(rows, 1):
            try:
                stored = json.loads(row["document_json"])
                if row["generation"] != index or row["ref"] not in self.evidence:
                    raise ValueError()
                evidence = self.evidence[row["ref"]]
                original = {"schema_version": COMMAND_VERSION, "request_id": row["request_id"],
                            "draft_id": _DRAFT, "expected_generation": head.generation if head else 0,
                            "expected_head_sha256": head.witness_sha256 if head else None,
                            "evidence_sha256": draft_evidence_digest(_SCOPE, evidence),
                            "confirmed_freeze_digest_only": True}
                verified = compile_draft_witness(_SCOPE, original, head, evidence)
                if (canonical(stored) != row["document_json"] or canonical(verified) != row["document_json"]
                        or digest_json(original) != row["command_sha"] or verified["witness_sha256"] != row["proof_sha"]):
                    raise ValueError()
            except (ValueError, TypeError, KeyError) as error:
                raise APIError(409, "FIXTURE_EVIDENCE", "Saved fixture witness could not be verified.") from error
            head = VerifiedDraftHead(_SCOPE, _DRAFT, index, verified["witness_sha256"])
            history[row["request_id"]] = (row["command_sha"], verified)
        return head, history

    def __call__(self, env, respond):
        try:
            status, value = self._freeze(env)
        except APIError as error:
            status, value = error.status, error.public()
        except DraftWitnessError as error:
            status, value = 409, {"code": error.code, "error": str(error)}
        body = canonical(value).encode()
        respond(f"{status} {HTTPStatus(status).phrase}", list(_HEADERS.items()) + [("Content-Length", str(len(body)))])
        return [body]

    def _freeze(self, env):
        if env.get("PATH_INFO") != _PATH or env.get("REQUEST_METHOD") != "POST" or env.get("QUERY_STRING"):
            raise APIError(404, "FIXTURE_UNAVAILABLE", "Only the isolated Freeze command is available.")
        if (self.store.legacy is not self.root or self.accounts.store is not self.root
                or self.catalog.root is not self.root or self.store.scope != _SCOPE
                or self.root.workspace_id != "default" or self.accounts.public_signup
                or self.accounts.origin != _ORIGIN):
            raise APIError(404, "FIXTURE_UNAVAILABLE", "The owner/default fixture is not enabled.")
        if (env.get("HTTP_ORIGIN") != _ORIGIN or env.get("HTTP_X_CUTLINE_INTENT") != "studio"
                or env.get("CONTENT_TYPE") != "application/json"
                or env.get("HTTP_X_CUTLINE_WORKSPACE") != "default"
                or env.get("HTTP_X_CUTLINE_REVIEW_SCOPE") != "owner/default"):
            raise APIError(403, "FIXTURE_SCOPE", "Use the exact owner/default fixture.")
        cookie = env.get("HTTP_COOKIE", "")
        keys = [part.split("=", 1)[0].strip() for part in cookie.split(";")]
        if keys.count(SESSION_COOKIE) != 1 or WORKSPACE_COOKIE in keys:
            raise APIError(403, "FIXTURE_SCOPE", "Use the exact owner/default fixture.")
        size = env.get("CONTENT_LENGTH", "")
        if type(size) is not str or not size.isascii() or not size.isdigit() or len(size) > 4 or int(size) > 1024:
            raise APIError(400, "FIXTURE_COMMAND", "Use the bounded versioned fixture command.")
        data = read_wsgi_json(env)
        if data.pop("api_version", None) != API_VERSION or data.get("draft_id") != _DRAFT:
            raise APIError(400, "FIXTURE_COMMAND", "Use the exact versioned fixture command.")
        self.before_writer()  # Test barrier before acquiring the actual writer.
        with self.store.tx() as cx:
            # Crucially do not use .authenticated() (would open another connection).
            # The real owner token hash/identity/expiry query consumes this cx.
            if self.accounts._session(cx, cookie, self.accounts._now()) is None:
                raise APIError(401, "FIXTURE_SESSION", "The synthetic owner session is not current.")
            if cx.execute("SELECT 1 FROM owner_workspaces WHERE id='default'").fetchone() is None:
                raise APIError(403, "FIXTURE_SCOPE", "The default fixture is not registered.")
            current, history = self._history(cx)
            ref = self._select(cx)
            command_sha = digest_json(data)
            request_id = data.get("request_id")
            old = history.get(request_id) if type(request_id) is str else None
            if old is not None:
                if command_sha != old[0]:
                    raise APIError(409, "FIXTURE_REPLAY_CONFLICT", "The original request is bound to other inputs.")
                return 200, {"replayed": True, **old[1]}
            witness = compile_draft_witness(_SCOPE, data, current, self.evidence[ref])
            if len(history) >= 8:
                raise APIError(409, "FIXTURE_EVIDENCE", "Fixture history limit.")
            cx.execute("INSERT INTO fixture_freeze_witness VALUES (?,?,?,?,?,?)", (
                witness["witness"]["generation"], data["request_id"], ref, command_sha,
                witness["witness_sha256"], canonical(witness)))
            return 201, {"replayed": False, **witness}


class DirectorFreezeAuthorityFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        net = patch("socket.socket", side_effect=_deny_network)
        net.start()
        self.addCleanup(net.stop)
        self.now = 2_000_000_000
        self.root = Store(Path(self.temp.name).resolve() / "owner")
        self.catalog = Workspaces(self.root)
        self.store = V3Store(self.root, _SCOPE)
        self.accounts = self.account("12345678901")
        self.cookie = self.issue(self.accounts, "owner-fixture")
        self.other_accounts = self.account("12345678902")
        self.foreign = self.issue(self.other_accounts, "other-fixture")
        scope = _SCOPE
        cases = json.loads((Path(__file__).parent / "fixtures/v3_director/corpus.json").read_text())["cases"]
        sample, evidence = cases[0], {}
        sources = sample["brief"]["sources"]
        duration = sample["brief"]["duration_policy"]
        intent = DurationIntent(duration["minimum_frames"], None)
        brief = {k: v for k, v in sample["brief"].items() if k not in ("sources", "duration_policy")}
        pins = _pins()
        for label, raw in (("A", canonical(sample["candidate"])), ("B", canonical(sample["candidate"]) + " ")):
            approved = preview(scope, {"api_version": API_VERSION, "duration_intent": intent.to_document(),
                "maximum_frames": duration["maximum_frames"], "brief": brief, "sources": sources,
                "response": raw, "quote_ceiling_cents": None})
            compiled = compile_execution(canonical(sample["candidate"]["manifest"]), capabilities=offline_profiles(), scope=scope)
            self.assertTrue(compiled.valid, compiled.issues)
            evidence[label] = DraftWitnessEvidence(scope, intent, duration["maximum_frames"],
                approved["proposed_preferred_frames"], approved["planned_frames"], digest_json(brief), digest_json(sources),
                sha256(raw.encode()).hexdigest(), digest_json(compiled.revision.manifest), compiled.revision.digest,
                digest_json(pins), digest_json(pins["capabilities"]))
        self.evidence = evidence
        with self.store.tx() as cx:
            # Fixture-only DDL, no normal startup/runtime integration.
            cx.execute("CREATE TABLE fixture_freeze_current(singleton INTEGER PRIMARY KEY CHECK(singleton=1), ref TEXT NOT NULL)")
            cx.execute("INSERT INTO fixture_freeze_current VALUES (1,'A')")
            cx.execute("CREATE TABLE fixture_freeze_witness(generation INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,"
                       " ref TEXT NOT NULL, command_sha TEXT NOT NULL, proof_sha TEXT NOT NULL, document_json TEXT NOT NULL)")
        self.app = self.adapter()

    def account(self, sub):
        return GoogleAccounts(self.root, env={"CUTLINE_PUBLIC_ORIGIN": _ORIGIN,
            "CUTLINE_GOOGLE_CLIENT_ID": "freeze-fixture.apps.googleusercontent.com",
            "CUTLINE_GOOGLE_CLIENT_SECRET": "synthetic-unusable-fixture", "CUTLINE_GOOGLE_OWNER_SUB": sub},
            clock=lambda: self.now, transport=_deny_network)

    def issue(self, accounts, label, *, ttl=60):
        # Seed exactly the stock hash/identity/time row; no OAuth transport.
        token = base64.urlsafe_b64encode(sha256(label.encode()).digest()).decode().rstrip("=")
        with self.root.tx() as cx:
            cx.execute("INSERT INTO account_owner_session VALUES (?,?,?,?)",
                       (sha256(token.encode()).hexdigest(), accounts._identity, self.now, self.now + ttl))
        return f"{SESSION_COOKIE}={token}"

    def adapter(self, **options):
        return _FixtureFreeze(self.root, self.catalog, self.store, self.accounts, self.evidence, **options)

    def request(self, command, *, app=None, cookie=None, **headers):
        raw = json.dumps({"api_version": API_VERSION, **command}).encode()
        env = {"PATH_INFO": _PATH, "QUERY_STRING": "", "REQUEST_METHOD": "POST",
               "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw),
               "HTTP_ORIGIN": _ORIGIN, "HTTP_X_CUTLINE_WORKSPACE": "default",
               "HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default", "HTTP_X_CUTLINE_INTENT": "studio",
               "HTTP_COOKIE": self.cookie if cookie is None else cookie, **headers}
        status = []
        data = b"".join((app or self.app)(env, lambda value, _: status.append(int(value.split()[0]))))
        return status[0], json.loads(data)

    def command(self, label, id_, head=None):
        return {"schema_version": COMMAND_VERSION, "draft_id": _DRAFT, "request_id": id_ * 32,
                "expected_generation": head["witness"]["generation"] if head else 0,
                "expected_head_sha256": head["witness_sha256"] if head else None,
                "evidence_sha256": draft_evidence_digest(_SCOPE, self.evidence[label]),
                "confirmed_freeze_digest_only": True}

    def current(self, label):
        with self.store.tx() as cx:
            cx.execute("UPDATE fixture_freeze_current SET ref=? WHERE singleton=1", (label,))

    def snapshot(self):
        with self.store.tx(False) as cx:
            tables = cx.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                                "AND (name IN ('runs','steps','budget_records','all_exposure','account_suggestion_spend') "
                                "OR name GLOB 'v3_*') ORDER BY name").fetchall()
            result = {}
            for row in tables:
                name = row["name"]
                self.assertRegex(name, r"^[a-z0-9_]+$")
                result[name] = sorted((tuple(r) for r in cx.execute(f'SELECT * FROM "{name}"')), key=repr)
            return result

    def history(self):
        with self.store.tx(False) as cx:
            return [tuple(row) for row in cx.execute("SELECT * FROM fixture_freeze_witness ORDER BY generation")]

    def test_owner_scope_expiry_and_current_source_held_before_append(self):
        untouched = self.snapshot()
        a = self.command("A", "1")
        self.assertTrue(self.other_accounts.authenticated(self.foreign))
        self.assertFalse(self.accounts.authenticated(self.foreign))
        self.assertEqual(self.request(a, cookie=self.foreign)[0], 401)
        self.assertEqual(self.request(a, HTTP_X_CUTLINE_REVIEW_SCOPE="other/default")[0], 403)
        self.assertEqual(self.request(a, cookie=self.cookie + "; " + WORKSPACE_COOKIE + "=default")[0], 403)
        self.current("B")
        self.assertEqual(self.request(a)[1]["code"], "DRAFT_WITNESS_EVIDENCE_STALE")
        self.now += 60
        self.assertEqual(self.request(self.command("B", "1"))[0], 401)
        self.assertEqual(self.history(), [])
        self.assertEqual(self.snapshot(), untouched)

    def test_real_logout_wins_before_waiting_writer_and_denies_old_receipt_readback(self):
        self.assertTrue(self.accounts.authenticated(self.cookie))
        a = self.command("A", "1")
        first_status, first = self.request(a)
        self.assertEqual(first_status, 201, first)
        untouched_after_first = self.history()
        fresh = self.command("A", "2", first)
        waiting, go = Event(), Event()
        def pause():
            waiting.set()
            if not go.wait(4):
                raise AssertionError("Fixture barrier expired")
        with ThreadPoolExecutor(max_workers=1) as workers:
            future = workers.submit(self.request, fresh, app=self.adapter(before_writer=pause))
            try:
                self.assertTrue(waiting.wait(4))
                self.accounts.logout(self.cookie)
                self.assertFalse(self.accounts.authenticated(self.cookie))
            finally:
                go.set()
            self.assertEqual(future.result(timeout=4)[0], 401)
        self.assertEqual(self.request(a)[0], 401)
        self.assertEqual(self.history(), untouched_after_first)

    def test_a_b_a_distinct_heads_and_exact_replay_after_adapter_restart(self):
        untouched = self.snapshot()
        first_cmd = self.command("A", "1")
        first_status, first = self.request(first_cmd)
        self.assertEqual(first_status, 201, first)
        self.current("B")
        second_status, second = self.request(self.command("B", "2", first))
        self.assertEqual(second_status, 201, second)
        self.current("A")
        third_status, third = self.request(self.command("A", "3", second))
        self.assertEqual(third_status, 201, third)
        self.assertEqual([x["witness"]["generation"] for x in (first, second, third)], [1, 2, 3])
        self.assertNotEqual(first["witness_sha256"], third["witness_sha256"])
        self.assertEqual(first["witness"]["evidence_sha256"], third["witness"]["evidence_sha256"])
        self.assertEqual(self.request({**first_cmd, "request_id": "4" * 32})[1]["code"], "DRAFT_WITNESS_STALE")
        self.assertEqual(self.request(first_cmd, app=self.adapter()), (200, {**first, "replayed": True}))
        self.assertEqual(self.request({**first_cmd, "expected_generation": 2})[1]["code"], "FIXTURE_REPLAY_CONFLICT")
        self.assertIsNone(third["witness"]["original_intent"]["preferred_frames"])
        self.assertFalse(third["witness"]["length_adopted"])
        self.assertFalse(third["witness"]["provider_dispatch_authorized"])
        self.assertEqual(len(self.history()), 3)
        self.assertEqual(self.snapshot(), untouched)

    def test_same_head_concurrency_advances_once(self):
        untouched = self.snapshot()
        barrier = Barrier(2)
        app = self.adapter(before_writer=lambda: barrier.wait(4))
        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(lambda id_: self.request(self.command("A", id_), app=app), ("1", "2")))
        self.assertEqual(sorted(status for status, _ in outcomes), [201, 409])
        self.assertEqual([v["code"] for status, v in outcomes if status == 409], ["DRAFT_WITNESS_STALE"])
        self.assertEqual(len(self.history()), 1)
        self.assertEqual(self.snapshot(), untouched)

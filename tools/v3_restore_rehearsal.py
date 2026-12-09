"""Execute an isolated synthetic backup/restore rehearsal, never an existing volume.

Only --output (a NEW directory) and an exact clean --expected-commit are accepted.
All provider responses are explicit fixtures, Python sockets are denied, and no
host/Docker command is available. Retained output is private fixture evidence,
not authorization to restore production or proof of production RPO/RTO.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cutline import media, providers
from cutline.db import Conflict, Store
from cutline.engine import Engine
from cutline.legacy_polling import RecoveryCursor, StageDeferred
from cutline.provider_settings import load_for_run, save_settings
from cutline.server import Studio
from cutline.v3.api import V3API
from cutline.v3.assets import AssetStore
from cutline.v3.costing import BudgetLedger, CATEGORIES, Charge, Quote, Tariff
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.provider_adapters import (MODEL, OmniAdapter, ProviderIdentity, ProviderJournal,
    TransportResponse, normalize_interaction, prepare_omni_request)
from cutline.v3.registry import offline_profiles
from cutline.v3.media_probe import MediaError as V3MediaError
from cutline.v3.render import offline_handlers, validate_export
from cutline.v3.review_service import ReviewService
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_candidate_evidence import EvidenceError, source_identity
from tools.v3_render_fixture import fixture_manifest
from tools.v3_restore_inventory import (RecoveryError, backup, digest, file_record,
    inventory, read_database, read_json, require, restore, save_new, seal_contract,
    create_fixture_controls, validate_fixture_controls, verify_restore_evidence, snapshot_fence)

SCHEMA = "cutline.restore-rehearsal.v1"
FIXTURE_KEY = "offline-recovery-fixture-not-a-provider-key"
FIXTURE_STORAGE = base64.urlsafe_b64encode(hashlib.sha256(b"public offline recovery fixture storage key").digest()).decode()
PASSWORD = "offline-recovery-fixture-owner-password"
LEGACY_RECEIPT, V3_RECEIPT = "fixture-legacy-original", "fixture-v3-original"
V3_ATTEMPT, UNKNOWN_ATTEMPT = "fixture-post-boundary", "fixture-uncertain"


@contextmanager
def offline_environment():
    # Never read a user's provider or storage secret into the fixture. Its
    # publicly known key is deliberately unsuitable for protecting user data.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("CUTLINE_", "GOOGLE_"))}
    env.update(CUTLINE_ENABLE_LIVE="0", CUTLINE_V3_OFFLINE="1",
               CUTLINE_STORAGE_ENCRYPTION_KEY=FIXTURE_STORAGE)
    with patch.dict(os.environ, env, clear=True), patch("socket.socket", side_effect=AssertionError("REHEARSAL_NETWORK_FORBIDDEN")) as sockets:
        yield sockets


def _response(receipt, status="in_progress", raw_video=None):
    value = {"id": receipt, "status": status, "model": MODEL, "steps": []}
    if raw_video is not None:
        value["steps"] = [{"type": "model_output", "content": [{"type": "video", "mime_type": "video/mp4",
                            "data": base64.b64encode(raw_video).decode()}]}]
    return TransportResponse(200, canonical(value).encode())


class FixtureTransport:
    offline_fixture = True

    def __init__(self, *responses, before_response=None):
        self.responses, self.before_response, self.calls = list(responses), before_response, []

    def request(self, request):
        self.calls.append({"method": request.method, "url": request.url,
                           "credential_version": request.credential_version,
                           "provider_account_id": request.provider_account_id})
        if self.before_response:
            callback, self.before_response = self.before_response, None
            callback()
        require(bool(self.responses), "UNEXPECTED_FIXTURE_REQUEST")
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


class Fixture:
    """Real stores, catalogs, graph/media handlers and simulated paid requests."""
    def __init__(self, root, *, actual_media=True):
        self.root, self.actual_media = Path(root), actual_media
        self.root.mkdir(mode=0o700, exist_ok=False)
        save_new(self.root / "FIXTURE_ONLY.json", {"schema_version": SCHEMA, "synthetic": True})
        self.store = Store(self.root, allow_legacy_key=False)
        self.studio = Studio(self.store, PASSWORD)
        self.child = self.studio.workspaces.store(self.studio.workspaces.create("Recovery fixture workspace"))
        self.member_id = "a" * 32
        self.member = self.studio.tenants.workspaces(self.member_id).store("default")
        self.scope = TrustedScope("owner", "default")
        self.v3 = V3Store(self.store, self.scope)
        for account, workspace, store in self.studio.tenants.worklist((), skip_unavailable=False):
            scope = TrustedScope(account or "owner", workspace)
            RecoveryCursor(store)
            versioned = V3Store(store, scope)
            V3API(store, scope, enabled=True)
            ReviewService(versioned)
        with self.store.tx() as cx:
            save_settings(cx, {"enabled": True, "key": FIXTURE_KEY})
        self.now = float(int(time.time()))
        self.ids = {}
        self.ids["legacy_completed"] = self.store.create("Completed local restore fixture", "Kore", "fixture", 0)
        if actual_media:
            Engine(self.store, allow_live=False).tick()
            require(self.store.view(self.ids["legacy_completed"])["state"] == "review", "LEGACY_FIXTURE_FAILED")
            with self.store.tx(False) as cx:
                self.manifest = json.loads(cx.execute("SELECT manifest FROM runs WHERE id=?", (self.ids["legacy_completed"],)).fetchone()[0])
        else:
            self.manifest = [{"beat": i, "frames": 90, "seconds": 3, "text": text, "prompt": prompt}
                             for i, (text, prompt) in enumerate(media.FIXTURE, 1)]
            folder = self.root / self.ids["legacy_completed"]
            folder.mkdir()
            (folder / "script.json").write_text(json.dumps(media.FIXTURE))
            (folder / "preflight.mp4").write_bytes(b"unit fixture, not media evidence")
            for index in range(1, 5):
                (folder / f"voice-{index}.wav").write_bytes(b"unit fixture voice")
                (folder / f"shot-{index}.mp4").write_bytes(b"unit fixture video")
            with self.store.tx() as cx:
                cx.execute("UPDATE runs SET state='review',manifest=? WHERE id=?", (json.dumps(self.manifest), self.ids["legacy_completed"]))
        for shot in self.manifest:
            shot.update(model=providers.VIDEO_MODEL, ceiling=shot["seconds"] * providers.VIDEO_CENTS_PER_SECOND)
        self.ids["legacy_post"] = self._paid_run("Awaiting post-snapshot receipt")
        self.ids["legacy_partial"] = self._paid_run("Partially completed paid fixture")
        partial = self.ids["legacy_partial"]
        self._paid_shot(partial)
        file_record(self.root / self.ids["legacy_completed"] / "shot-1.mp4", destination=self.root / partial / "shot-1.mp4")
        self.store.transition(partial, "shot 1", "done", artifact="shot-1.mp4")
        self.store.hold(partial, "Local source preserved; remaining work held")
        self.ids["legacy_accepted"] = self._paid_run("Already accepted paid fixture")
        accepted = self.ids["legacy_accepted"]
        self._paid_shot(accepted)
        RecoveryCursor(self.store, clock=lambda: self.now, poll_delay=0).accept(accepted, "shot 1", "fixture-accepted-earlier", {"status": "in_progress"})
        self.store.hold(accepted, "Original accepted receipt remains held")
        self.ids["legacy_uncertain"] = self._paid_run("Unknown paid outcome fixture")
        uncertain = self.ids["legacy_uncertain"]
        self._paid_shot(uncertain)
        self.store.transition(uncertain, "shot 1", "uncertain", reason="Fixture unknown outcome")
        self.store.hold(uncertain, "Keep original uncertain exposure")
        self.ids["legacy_pending"] = self.store.create("Never dispatched fixture", "Kore", "live", 550, pin_provider=True)
        self.store.step(self.ids["legacy_pending"], "script", 0, "gemini", 10)
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='hold' WHERE id=?", (self.ids["legacy_pending"],))
        revision = compile_execution(canonical(fixture_manifest(2)), capabilities=offline_profiles(), scope=self.scope).revision
        self.ids["v3_export"] = self.v3.create(revision, request_id="restore-export")
        if actual_media:
            Worker(self.v3, handlers=offline_handlers()).run_until_idle(self.ids["v3_export"])
            require(self.v3.get_run(self.ids["v3_export"])["state"] == "review", "V3_FIXTURE_FAILED")
            self.review_id = ReviewService(self.v3).create_session(self.ids["v3_export"], {"request_id": "restore-review"})["session_id"]
        else:
            self.review_id = None
            with self.v3.tx() as cx:
                cx.execute("UPDATE v3_runs SET state='hold' WHERE id=?", (self.ids["v3_export"],))
        planned = compile_execution(canonical(fixture_manifest(4)), capabilities=offline_profiles(), scope=self.scope).revision
        self.ids["v3_pending"] = self.v3.create(planned, request_id="restore-pending")
        with self.v3.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='hold' WHERE id=?", (self.ids["v3_pending"],))
        with self.store.tx(False) as cx:
            self.key_pin = cx.execute("SELECT provider_key_version FROM runs WHERE id=?", (self.ids["legacy_post"],)).fetchone()[0]
        self.ledger = BudgetLedger(self.store, "owner/default")
        self.journal = ProviderJournal(self.v3, self.ledger)
        self.requests = {}
        for attempt in (V3_ATTEMPT, UNKNOWN_ATTEMPT):
            request = prepare_omni_request({"mode": "text_to_video", "prompt": "Synthetic recovery fixture request, no provider generation.",
                "duration_seconds": 3, "width": 720, "height": 1280}, identity=ProviderIdentity(
                    self.scope, self.ids["v3_pending"], planned.revision_id, "video-shot-0", attempt, self.key_pin, "fixture-account"))
            quote = Quote("owner/default", self.ids["v3_pending"], planned.revision_id, request.digest, "fixture-tariff-not-a-real-price",
                (Charge("fixture-video", "video", Tariff("fixture", "v1", "operation", 100000, evidence_ref="fixture:zero-real-money"), 1, 1, 1),),
                tuple((kind, "No external charge in an offline fixture") for kind in sorted(CATEGORIES - {"video"})), int(self.now), int(self.now) + 3600)
            self.ledger.reserve(quote, attempt_id=attempt, approved_cents=10, run_cap_cents=100,
                                credential_version=self.key_pin, provider_model=MODEL)
            self.journal.prepare(request)
            self.requests[attempt] = request
        uncertain_transport = FixtureTransport(TimeoutError("offline outcome unknown"))
        self.adapter(uncertain_transport).submit(UNKNOWN_ATTEMPT)
        require(self.ledger.inspect(UNKNOWN_ATTEMPT)["state"] == "uncertain", "UNCERTAINTY_NOT_RETAINED")
        self.original_uncertain_creates = len(uncertain_transport.calls)
        child_scope = TrustedScope("owner", self.child.workspace_id)
        child_v3 = V3Store(self.child, child_scope)
        child_revision = compile_execution(canonical(fixture_manifest(2)), capabilities=offline_profiles(), scope=child_scope).revision
        child_id = child_v3.create(child_revision, request_id="unstarted-child")
        with child_v3.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='hold' WHERE id=?", (child_id,))
        # Current settings deliberately point at another fictional key. Restore
        # must recover with the original pinned version, never borrow this one.
        with self.store.tx() as cx:
            save_settings(cx, {"enabled": True, "key": "another-offline-fixture-key-never-to-be-borrowed"})
        self.studio.tenants.admission.bootstrap()
        self.contract = seal_contract(self.root)

    def _paid_run(self, title):
        rid = self.store.create(title, "Kore", "live", 550, pin_provider=True)
        folder = self.root / rid
        folder.mkdir()
        origin = self.root / self.ids["legacy_completed"]
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='running',manifest=? WHERE id=?", (json.dumps(self.manifest), rid))
        for name, ordinal, filename in (("script", 0, "script.json"), *((f"narration {i}", i, f"voice-{i}.wav") for i in range(1, 5))):
            self.store.step(rid, name, ordinal, "gemini", 10)
            self.store.dispatch(rid, name)
            file_record(origin / filename, destination=folder / filename)
            self.store.transition(rid, name, "done", artifact=filename)
        file_record(origin / "preflight.mp4", destination=folder / "preflight.mp4")
        return rid

    def _paid_shot(self, rid):
        self.store.step(rid, "shot 1", 11, providers.VIDEO_PROVIDER, self.manifest[0]["ceiling"])
        self.store.dispatch(rid, "shot 1")

    def adapter(self, transport, *, journal=None, now=None):
        return OmniAdapter(journal or self.journal, transport=transport, credential_version=self.key_pin,
                           provider_account_id="fixture-account", clock=lambda: self.now if now is None else now)

    def snapshot_during_requests(self, destination, *, checkpoint=lambda _: None):
        retained = {}
        response = _response(V3_RECEIPT)
        transport = FixtureTransport(response, before_response=lambda: retained.update(backup(
            self.root, destination, self.contract, checkpoint=checkpoint)))
        fixture = self
        class PendingLegacy:
            def submit_with_observation(self, shot):
                retained["legacy_create_count"] = retained.get("legacy_create_count", 0) + 1
                fixture.adapter(transport).submit(V3_ATTEMPT)
                return LEGACY_RECEIPT, {"id": LEGACY_RECEIPT, "status": "in_progress"}
        engine = Engine(self.store, live=PendingLegacy(), poll_delay=0, clock=lambda: self.now)
        with self.store.tx(False) as cx:
            run = dict(cx.execute("SELECT * FROM runs WHERE id=?", (self.ids["legacy_post"],)).fetchone())
        try:
            engine.stage(run, self.root / run["id"], "shot 1", 11, "shot-1.mp4", None,
                         provider=providers.VIDEO_PROVIDER, ceiling=self.manifest[0]["ceiling"],
                         shot=self.manifest[0], adapter=engine.live)
        except StageDeferred:
            pass
        require("manifest_sha256" in retained, "BACKUP_DID_NOT_COMPLETE")
        retained["v3_create_count"] = sum(call["method"] == "POST" for call in transport.calls)
        self.store.hold(self.ids["legacy_post"], "Snapshot ended before this acceptance")
        self.initial_v3_response = response.body.decode()
        return retained


def operation_census(root, contract):
    result = []
    for item in contract["catalog"]:
        directory = item["directory"]
        with read_database(Path(root) / directory / "studio.sqlite3") as cx:
            for row in cx.execute("SELECT b.run_id,b.step,b.ceiling,b.disposition,r.provider_key_version,r.provider_models,s.state,s.request_id "
                                  "FROM budget_records b JOIN runs r ON r.id=b.run_id JOIN steps s ON s.run_id=b.run_id AND s.name=b.step ORDER BY b.run_id,b.step"):
                result.append({"directory": directory, "kind": "legacy", **dict(row)})
            for row in cx.execute("SELECT attempt_id,scope,run_id,revision_id,request_digest,quote_digest,credential_version,provider_model,authorized_cents,run_cap_cents,ceiling,state,disposition,receipt_ref FROM v3_spend_reservations ORDER BY attempt_id"):
                result.append({"directory": directory, "kind": "v3", **dict(row)})
            for table in ("replaced_attempts", "replaced_narration_attempts", "replaced_script_attempts", "account_suggestion_spend"):
                for row in cx.execute("SELECT * FROM " + table + " ORDER BY rowid"):
                    result.append({"directory": directory, "kind": table, **dict(row)})
    return result


def capture_tail(fixture, snapshot, checkpoint_digest, destination):
    with snapshot_fence(fixture.root, fixture.contract):
        return _capture_tail_locked(fixture, snapshot, checkpoint_digest, destination)


def _capture_tail_locked(fixture, snapshot, checkpoint_digest, destination):
    baseline = read_json(Path(snapshot) / "manifest.json")
    require(digest(baseline) == checkpoint_digest, "TAIL_CHECKPOINT_MISMATCH")
    rid = fixture.ids["legacy_post"]
    with fixture.store.tx(False) as cx:
        legacy = {name: dict(cx.execute(query, (rid,)).fetchone()) for name, query in (
            ("run", "SELECT * FROM runs WHERE id=?"),
            ("step", "SELECT * FROM steps WHERE run_id=? AND name='shot 1'"),
            ("budget", "SELECT * FROM budget_records WHERE run_id=? AND step='shot 1'"),
            ("cursor", "SELECT * FROM legacy_video_poll_cursor WHERE run_id=? AND step='shot 1'"),
            ("acceptance", "SELECT * FROM legacy_video_poll_acceptance WHERE run_id=? AND step='shot 1'"))}
        v3 = {"request": fixture.requests[V3_ATTEMPT].to_dict(), "journal": dict(cx.execute(
            "SELECT * FROM v3_provider_attempts WHERE attempt_id=?", (V3_ATTEMPT,)).fetchone()),
            "reservation": dict(cx.execute("SELECT * FROM v3_spend_reservations WHERE attempt_id=?", (V3_ATTEMPT,)).fetchone()),
            "initial_response": fixture.initial_v3_response}
        audit, audit_bytes = {}, 0
        for table in ("events", "v3_provider_events", "v3_spend_events", "v3_spend_evidence"):
            retained = []
            for row in cx.execute("SELECT * FROM " + table + " ORDER BY rowid LIMIT 5001"):
                value = dict(row)
                audit_bytes += len(canonical(value).encode())
                require(len(retained) < 5000 and audit_bytes <= 8 * 1024 * 1024, "RECONCILIATION_AUDIT_LIMIT")
                retained.append(value)
            audit[table] = retained
    value = {"schema_version": SCHEMA, "checkpoint_sha256": checkpoint_digest, "contract_sha256": digest(fixture.contract),
             "source_inventory": inventory(fixture.root, fixture.contract), "operation_census": operation_census(fixture.root, fixture.contract),
             "legacy": legacy, "v3": v3, "retained_audit": audit,
             "boundary": "Known fixture requests were dispatching in the snapshot; these acknowledgements committed afterward.",
             "exhaustive_for_fixture": True, "production_authority": False}
    save_new(destination, value)
    return digest(value)


def open_restored(root):
    store = Store(root, allow_legacy_key=False, require_existing=True)
    studio = Studio(store, PASSWORD)
    return store, studio, V3Store(store, TrustedScope("owner", "default"))


def reconcile(restored, tail_path, *, expected_tail, checkpoint_digest, contract,
              controls, image_labels, checkpoint=lambda _: None):
    """Narrow explicit acknowledgement replay; missing/new/contradictory work holds."""
    restored = Path(restored)
    validate_fixture_controls(controls, contract, image_labels)
    verify_restore_evidence(restored, checkpoint_digest, contract)
    tail = read_json(tail_path)
    require(digest(tail) == expected_tail and tail.get("schema_version") == SCHEMA
            and tail.get("checkpoint_sha256") == checkpoint_digest and tail.get("contract_sha256") == digest(contract)
            and tail.get("exhaustive_for_fixture") is True and tail.get("production_authority") is False, "RECEIPT_TAIL_UNTRUSTED")
    root = restored / "data"
    inventory(root, contract)
    before = operation_census(root, contract)
    def identity(row):
        ignored = {"state", "request_id", "receipt_ref", "disposition"}
        return {k: v for k, v in row.items() if k not in ignored}
    require(sorted(map(digest, map(identity, before))) == sorted(map(digest, map(identity, tail["operation_census"]))), "POST_SNAPSHOT_OPERATION_HOLD")
    store, studio, v3 = open_restored(root)
    legacy = tail["legacy"]
    rid = legacy["run"]["id"]
    with store.tx(False) as cx:
        run = dict(cx.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone())
        step = dict(cx.execute("SELECT * FROM steps WHERE run_id=? AND name='shot 1'", (rid,)).fetchone())
        budget = dict(cx.execute("SELECT * FROM budget_records WHERE run_id=? AND step='shot 1'", (rid,)).fetchone())
    require(all(run[k] == legacy["run"][k] for k in ("provider_key_version", "provider_models", "manifest", "cap", "mode"))
            and budget == legacy["budget"] and step["ceiling"] == legacy["step"]["ceiling"]
            and step["provider"] == legacy["step"]["provider"], "LEGACY_PIN_OR_RESERVATION_CHANGED")
    require(legacy["step"]["state"] == "accepted" and legacy["step"]["request_id"] == LEGACY_RECEIPT
            and legacy["cursor"]["total_reads"] == 0 and legacy["acceptance"]["capture_error"] is None
            and legacy["cursor"]["pins_digest"] == RecoveryCursor._pins(run, {**step, "request_id": LEGACY_RECEIPT}), "UNSUPPORTED_RECEIPT_TAIL")
    cursor = RecoveryCursor(store, clock=lambda: legacy["cursor"]["deadline"] - 600, poll_delay=0)
    if step["state"] == "dispatching" and step["request_id"] is None:
        observation = json.loads(legacy["acceptance"]["observation_json"])
        require(hashlib.sha256(legacy["acceptance"]["observation_json"].encode("ascii")).hexdigest() == legacy["acceptance"]["observation_sha"], "INITIAL_RESPONSE_CHANGED")
        cursor.accept(rid, "shot 1", LEGACY_RECEIPT, observation)
    else:
        require(step["state"] == "accepted" and step["request_id"] == LEGACY_RECEIPT, "LEGACY_RECEIPT_CONFLICT")
    checkpoint("legacy_receipt")
    ledger = BudgetLedger(store, "owner/default")
    journal = ProviderJournal(v3, ledger)
    request = journal.request(V3_ATTEMPT)
    saved = journal._row(V3_ATTEMPT)
    require(request.to_dict() == tail["v3"]["request"] and saved["dispatch_count"] == 1
            and saved["poll_count"] == saved["file_poll_count"] == saved["download_count"] == 0,
            "V3_REQUEST_OR_READ_HISTORY_CHANGED")
    result = normalize_interaction(tail["v3"]["initial_response"].encode(), request=request, expected_receipt=V3_RECEIPT)
    require(result.status == "in_progress" and tail["v3"]["journal"]["receipt"] == V3_RECEIPT
            and json.loads(tail["v3"]["journal"]["observation_json"]) == json.loads(result.evidence_json), "V3_RECEIPT_TAIL_CHANGED")
    if saved["receipt"] is None:
        require(saved["phase"] == "dispatching", "V3_OUTCOME_UNCERTAIN_HOLD")
        journal.acknowledge(V3_ATTEMPT, V3_RECEIPT, result.response_digest)
    checkpoint("v3_acknowledged")
    saved = journal._row(V3_ATTEMPT)
    require(saved["receipt"] == V3_RECEIPT, "V3_RECEIPT_CONFLICT")
    financial = journal._budget(request)
    # The library deliberately records its receipt before the ledger outcome.
    # An interruption in that gap must advance the SAME reservation, not submit
    # again or keep an otherwise recoverable acknowledgement permanently stuck.
    if financial["state"] in ("dispatching", "uncertain"):
        ledger.record_outcome(V3_ATTEMPT, state="accepted", receipt_ref=V3_RECEIPT)
    else:
        require(financial["state"] == "accepted" and financial["receipt_ref"] == V3_RECEIPT, "V3_RECEIPT_CONFLICT")
    if saved["observation_json"] is None:
        require(saved["phase"] == "accepted" and saved["provider_status"] is None, "V3_OBSERVATION_CONFLICT")
        journal.observe(V3_ATTEMPT, result)
    else:
        require(saved["provider_status"] == result.status and json.loads(saved["observation_json"]) == json.loads(result.evidence_json), "V3_OBSERVATION_CONFLICT")
    checkpoint("v3_observed")
    journal.schedule(V3_ATTEMPT, "poll", tail["v3"]["journal"]["next_poll_at"])
    checkpoint("v3_receipt")
    validate_fixture_controls(controls, contract, image_labels)
    with store.tx() as cx:
        cx.execute("UPDATE runs SET state=CASE WHEN state IN ('queued','running') THEN 'hold' ELSE state END,recovery_only=1 WHERE mode='live'")
        cx.execute("UPDATE v3_runs SET state='hold',public_error='Isolated restore: live dispatch remains disabled' WHERE state IN ('queued','running')")
    checkpoint("restored_dispatch_hold")
    require(operation_census(root, contract) == tail["operation_census"], "RECONCILED_EXPOSURE_MISMATCH")
    record = {"schema_version": SCHEMA, "checkpoint_sha256": checkpoint_digest, "tail_sha256": expected_tail,
              "legacy_receipt": LEGACY_RECEIPT, "v3_receipt": V3_RECEIPT,
              "original_credential_version": request.identity.credential_version,
              "unresolved_attempts": [UNKNOWN_ATTEMPT], "dispatch_held": True, "new_provider_submissions": 0}
    existing = restored / "reconciled.json"
    if existing.exists():
        require(read_json(existing) == record, "RECONCILIATION_REPLAY_CONFLICT")
    else:
        save_new(existing, record)
    return record


def verify_exports(root, contract):
    start = time.perf_counter()
    observed = inventory(root, contract)
    store, studio, versioned = open_restored(root)
    result = []
    for exported in observed["exports"]:
        if exported["kind"] == "legacy":
            current = store if exported["directory"] == "." else None
            require(current is not None, "UNSUPPORTED_FIXTURE_EXPORT_SCOPE")
            with current.tx(False) as cx:
                manifest = json.loads(cx.execute("SELECT manifest FROM runs WHERE id=?", (exported["run_id"],)).fetchone()[0])
            media.verify(Path(root) / exported["directory"] / exported["path"], manifest)
            require(any(row["id"] == exported["run_id"] for row in current.library_page()[0]), "LEGACY_EXPORT_INDEX_MISSING")
        else:
            assets = AssetStore(versioned)
            actual = versioned.artifact_for_run(exported["run_id"], "_render")
            require(actual == exported["revision_id"], "RESTORED_EXPORT_REVISION_CHANGED")
            artifact = assets.get(actual)
            timeline_id = versioned.artifact_for_run(exported["run_id"], "_timeline")
            timeline = read_json(assets.path(assets.get(timeline_id), verify=True))
            report = validate_export(assets.path(artifact, verify=True), timeline)
            require(report["artifact_sha256"] == exported["sha256"] and report["technical_status"] == "pass", "RESTORED_EXPORT_INVALID")
            api = V3API(store, versioned.scope, enabled=True)
            require(api.artifact(exported["run_id"], actual).sha256 == exported["sha256"], "RESTORED_EXPORT_API_MISMATCH")
        result.append({"kind": exported["kind"], "run_id": exported["run_id"], "sha256": exported["sha256"], "decode": "pass"})
    return {"seconds": time.perf_counter() - start, "exports": result, "creative_quality": "not_reviewed"}


def release_compatibility(root):
    """Use current helper's read-only checks and rejection branch; no host command."""
    path = ROOT / "deploy/node404/deploy-cutline"
    loader = importlib.machinery.SourceFileLoader("rehearsal_release_contract", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    helper = importlib.util.module_from_spec(spec)
    loader.exec_module(helper)
    with read_database(Path(root) / "studio.sqlite3") as cx:
        cx.row_factory = None
        helper._assert_asset_history(cx)
        helper._assert_review_history(cx)
    with patch.object(helper, "invoke", side_effect=AssertionError("NO_HOST_COMMAND")), patch.object(helper, "write_production_file", side_effect=AssertionError("NO_HOST_MUTATION")):
        try:
            helper.switch("fixture-current", "fixture-old", {}, prior_budget_compatible=True, budget_activated=True,
                          prior_contract_compatible=True, contract_activated=True, prior_asset_compatible=False, asset_activated=True)
        except RuntimeError as error:
            require("forward repair" in str(error), "OLD_IMAGE_FENCE_FAILED")
        else:
            raise RecoveryError("OLD_IMAGE_WAS_ALLOWED")
    try:
        helper.assert_idle(Path(root), require_contract=True)
    except RuntimeError:
        idle_held = True
    else:
        idle_held = False
    require(idle_held, "UNRESOLVED_WORK_WAS_IDLE")
    return {"asset_schema": "supported", "review_schema": "supported", "incapable_rollback": "held",
            "unresolved_queue_switch": "held", "roll_forward": "current-compatible-reader", "host_commands": 0}


def recover_original_operations(restored, fixture, contract):
    store, studio, versioned = open_restored(Path(restored) / "data")
    rid = fixture.ids["legacy_post"]
    with store.tx(False) as cx:
        run = dict(cx.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone())
        key, models = load_for_run(cx, run, allow_legacy=False)
    require(key == FIXTURE_KEY and run["provider_key_version"] == fixture.key_pin, "ORIGINAL_KEY_NOT_RESTORED")
    calls = []
    source = fixture.root / fixture.ids["legacy_completed"] / "shot-1.mp4"
    class SavedLegacy:
        enabled = True
        def poll(self, receipt):
            require(receipt == LEGACY_RECEIPT, "LEGACY_RECEIPT_CHANGED")
            calls.append(("GET", receipt))
            return {"id": receipt, "status": "completed"}
        def download(self, path, result):
            file_record(source, destination=path)
        def submit(self, shot):
            raise AssertionError("RESTORE_MUST_NOT_REPURCHASE")
    store.resume(rid, recovery_only=True, require_pin=True)
    with patch("cutline.engine.Live", side_effect=lambda *, key, models: SavedLegacy() if key == FIXTURE_KEY else (_ for _ in ()).throw(AssertionError("PIN_CHANGED"))):
        worker = Engine(store, poll_delay=0, allow_live=False, clock=lambda: fixture.now + 30)
        for _ in range(8):
            if store.view(rid)["state"] != "queued":
                break
            worker.tick()
    require(calls == [("GET", LEGACY_RECEIPT)] and store.view(rid)["state"] == "hold", "LEGACY_RECOVERY_FAILED")
    with store.tx(False) as cx:
        require(cx.execute("SELECT state,request_id FROM steps WHERE run_id=? AND name='shot 1'", (rid,)).fetchone()[:] == ("done", LEGACY_RECEIPT), "LEGACY_RECEIPT_LOST")
        require(cx.execute("SELECT count(*) FROM budget_records WHERE run_id=? AND step='shot 2'", (rid,)).fetchone()[0] == 0, "RECOVERY_BOUGHT_NEXT_SHOT")
    require(file_record(Path(restored) / "data" / rid / "shot-1.mp4") == file_record(source), "RECOVERED_LEGACY_BYTES_CHANGED")
    ledger = BudgetLedger(store, "owner/default")
    journal = ProviderJournal(versioned, ledger)
    no_create = FixtureTransport()
    replay = fixture.adapter(no_create, journal=journal, now=fixture.now + 30)
    replay.submit(V3_ATTEMPT)
    replay.submit(UNKNOWN_ATTEMPT)
    require(not no_create.calls and ledger.inspect(UNKNOWN_ATTEMPT)["state"] == "uncertain", "DUPLICATE_OR_UNCERTAIN_PURCHASE")
    response = _response(V3_RECEIPT, "in_progress")
    reads = FixtureTransport(response)
    fixture.adapter(reads, journal=journal, now=fixture.now + 30).poll(V3_ATTEMPT)
    require([call["method"] for call in reads.calls] == ["GET"] and reads.calls[0]["credential_version"] == fixture.key_pin,
            "V3_ORIGINAL_RECEIPT_NOT_POLLED")
    pending = fixture.ids["legacy_pending"]
    before_pause_check = operation_census(Path(restored) / "data", contract)
    store.resume(pending, recovery_only=False, require_pin=True)
    Engine(store, live=SavedLegacy(), allow_live=studio.live.deployment_enabled).tick()
    paused = store.view(pending)
    require(paused["state"] == "hold" and "offline demos only" in paused["public_error"]
            and operation_census(Path(restored) / "data", contract) == before_pause_check, "RELEASE_KILL_SWITCH_FAILED")
    with store.tx() as cx:
        cx.execute("UPDATE runs SET recovery_only=1 WHERE id=?", (pending,))
    return {"legacy_receipt_polls": 1, "v3_receipt_polls": 1, "new_provider_submissions": 0,
            "uncertain_ceiling_cents": ledger.inspect(UNKNOWN_ATTEMPT)["ceiling"],
            "accepted_ceiling_cents": ledger.inspect(V3_ATTEMPT)["ceiling"], "next_legacy_purchase": "fenced",
            "paid_live_enabled": studio.live.deployment_enabled, "original_pin_retained": True,
            "release_kill_switch": "new_dispatch_held_with_unchanged_exposure"}


def build(output, expected_commit):
    identity = source_identity(expected_commit)
    output = Path(output).absolute()
    require(output.resolve() == output and not output.exists() and not output.is_relative_to(ROOT), "NEW_EXTERNAL_OUTPUT_REQUIRED")
    output.mkdir(mode=0o700)
    started = time.perf_counter()
    with offline_environment() as sockets:
        fixture = Fixture(output / "source-data")
        create_fixture_controls(output / "retained-control")
        save_new(output / "contract.json", fixture.contract)
        backup_result = fixture.snapshot_during_requests(output / "snapshot")
        tail_hash = capture_tail(fixture, output / "snapshot", backup_result["manifest_sha256"], output / "retained-operation-tail.json")
        save_new(output / "retained-checkpoint.json", {"snapshot": backup_result["manifest_sha256"], "tail": tail_hash,
                 "protected_epochs": fixture.contract["protected_epochs"], "required_image_labels": fixture.contract["required_image_labels"], "paid_dispatch": False})
        recovery_started = time.perf_counter()
        restore_result = restore(output / "snapshot", output / "restored", backup_result["manifest_sha256"], fixture.contract,
                                 controls=output / "retained-control", image_labels=fixture.contract["required_image_labels"])
        reconcile_started = time.perf_counter()
        reconciled = reconcile(output / "restored", output / "retained-operation-tail.json", expected_tail=tail_hash,
                               checkpoint_digest=backup_result["manifest_sha256"], contract=fixture.contract,
                               controls=output / "retained-control", image_labels=fixture.contract["required_image_labels"])
        reconciliation_seconds = time.perf_counter() - reconcile_started
        compatibility = {**release_compatibility(output / "restored" / "data"),
                         **validate_fixture_controls(output / "retained-control", fixture.contract, fixture.contract["required_image_labels"])}
        exports = verify_exports(output / "restored" / "data", fixture.contract)
        recovery = recover_original_operations(output / "restored", fixture, fixture.contract)
        final_inventory = inventory(output / "restored" / "data", fixture.contract)
        recovery_seconds = time.perf_counter() - recovery_started
        financial = lambda value: {row["directory"]: row["exposure_cents"] + row["suggestion_exposure_cents"] for row in value["databases"]}
        require(financial(final_inventory) == financial(read_json(output / "retained-operation-tail.json")["source_inventory"]),
                "FINANCIAL_EXPOSURE_LOST")
        require(sockets.call_count == 0 and recovery["paid_live_enabled"] is False, "NETWORK_OR_PAID_ACTIVATION")
        report = {"schema_version": SCHEMA, "source": identity, "date": "2026-12-09", "timezone": "Asia/Kolkata",
            "qualification": "isolated_synthetic_rehearsal_only", "fixture_classes": list(fixture.ids),
            "backup": backup_result, "restore": restore_result, "reconciliation": reconciled,
            "original_simulated_video_creates": {"post_boundary_legacy": backup_result["legacy_create_count"],
                "post_boundary_v3": backup_result["v3_create_count"], "earlier_uncertain_v3": fixture.original_uncertain_creates},
            "reconciliation_seconds": reconciliation_seconds, "compatibility": compatibility,
            "restored_exports": exports, "receipt_recovery": recovery,
            "final_inventory_sha256": digest(final_inventory), "elapsed_seconds": time.perf_counter() - started,
            "recovery_seconds": recovery_seconds, "final_exposure_cents_by_workspace": financial(final_inventory),
            "objectives": {"proposed_fixture_rto_seconds": 300, "financial_rpo": "zero omitted known receipts/reservations when the complete external tail is retained",
                           "fixture_rto_met": recovery_seconds <= 300,
                           "media_rpo": "exact declared snapshot boundary; missing/corrupt media holds", "production_objectives_verified": False},
            "socket_attempts": sockets.call_count, "provider_dispatch_authorized": False, "production_qualified": False,
            "limits": ["No proof of production retention, encryption-key escrow, host installation, registry image provenance or representative volume timing.",
                       "Tail completeness is established only for this controlled fixture; an unverified or additional operation holds recovery.",
                       "RESTORE_HOLD remains; no general restore command or permission to start a live worker is provided.",
                       "Actual local synthetic exports are decoded; no human creative acceptance is claimed."]}
        save_new(output / "final-inventory.json", final_inventory)
        save_new(output / "report.json", report)
    return {"outcome": "isolated_rehearsal_pass", "report": str(output / "report.json"),
            "recovery_seconds": report["recovery_seconds"], "provider_dispatch_authorized": False, "production_qualified": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(build(args.output, args.expected_commit), indent=2))
        return 0
    except (RecoveryError, EvidenceError, Conflict, media.MediaError, V3MediaError, sqlite3.Error, OSError, ValueError) as error:
        print(json.dumps({"outcome": "hold", "code": str(error) if isinstance(error, RecoveryError) else "REHEARSAL_UNAVAILABLE",
                          "provider_dispatch_authorized": False, "production_qualified": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""#85 worker/adapter crash contracts; all wire responses and rates are synthetic."""
import base64
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.plan_admission import COMPARISON_FIXTURE, PlanAdmission
from cutline.v3.provider_adapters import INTERACTIONS, MODEL, ORIGIN, TransportResponse
from cutline.v3.receipt_fixture import ReceiptFixtureAdmission
from cutline.v3.registry import offline_profiles
from cutline.v3.store import V3Store
from cutline.workspaces import Workspaces
from tools.v3_render_fixture import fixture_manifest


RECEIPT = "fixture_original_job"
FILE = ORIGIN + "/v1beta/files/fixture-video"
EXIT_LOST, EXIT_SAVED = 81, 82


def reply(**value):
    return TransportResponse(200, canonical(value).encode(), (("Content-Type", "application/json"),))


class FixtureTransport:
    offline_fixture = True

    def __init__(self, root, media_path, *, lose_reply=False, at_send=None, rate_limits=0, terminal=None):
        self.log = root / "fixture-wire.jsonl"
        self.media_path = media_path
        self.lose_reply = lose_reply
        self.at_send = at_send
        self.rate_limits = rate_limits
        self.terminal = terminal

    def request(self, request):
        # Observe the real adapter output without making a socket or storing a secret.
        with self.log.open("a", encoding="utf-8") as log:
            print(canonical({"method": request.method, "url": request.url, "pin": request.credential_version,
                "body_sha256": hashlib.sha256(request.body_json.encode()).hexdigest() if request.body_json else None,
                "bound": request.maximum_bytes, "redirects": request.allow_redirects}), file=log, flush=True)
            os.fsync(log.fileno())
        if (request.method, request.url) == ("POST", INTERACTIONS):
            if self.at_send is not None:
                self.at_send()
            if self.lose_reply:
                os._exit(EXIT_LOST)
            return reply(id=RECEIPT, status="in_progress", model=MODEL, steps=[])
        if (request.method, request.url) == ("GET", INTERACTIONS + "/" + RECEIPT):
            original = sum(json.loads(line)["url"] == request.url for line in self.log.read_text().splitlines())
            if original <= self.rate_limits:
                return TransportResponse(429, b"fixture throttled", (("Retry-After", "60"),))
            if self.terminal is not None:
                return reply(id=RECEIPT, status=self.terminal, model=MODEL, steps=[],
                             errors=[{"code":"FIXTURE_PROVIDER_FAILURE", "message":"private fixture error detail"}])
            return reply(id=RECEIPT, status="completed", model=MODEL, steps=[
                {"type": "model_output", "content": [{"type": "video", "mime_type": "video/mp4",
                                                     "uri": FILE + ":download?alt=media"}]}])
        if (request.method, request.url) == ("GET", FILE):
            media = self.media_path.read_bytes()
            return reply(name="files/fixture-video", state="ACTIVE", mimeType="video/mp4",
                sizeBytes=str(len(media)), sha256Hash=base64.b64encode(hashlib.sha256(media).digest()).decode())
        if (request.method, request.url) == ("GET", FILE + ":download?alt=media"):
            return TransportResponse(200, self.media_path.read_bytes(), (("Content-Type", "video/mp4"),))
        raise RuntimeError("An unexpected offline call was made")


def reopen(root):
    store = Workspaces(Store(root)).store("default")
    graph = V3Store(store, TrustedScope("offline_owner", "default"))
    return graph, ReceiptFixtureAdmission(graph, COMPARISON_FIXTURE)


def workspace(graph, fixture=None):
    studio = SimpleNamespace(live=SimpleNamespace(deployment_enabled=False), v3_offline_enabled=True)
    return WorkspaceWorker(studio, graph.scope.account_id, graph.scope.workspace_id, graph.legacy,
                           receipt_fixture=fixture)


def offline_tick(worker):
    with patch("socket.socket", side_effect=AssertionError("The fixture never opens sockets.")):
        return worker.tick()


def settle_fixture(ledger, aid):
    return ledger.reconcile(aid, evidence_id="synthetic_final_invoice", kind="confirmed_no_charge",
        amount_cents=0, actor="offline-qa", reason="Synthetic no-charge evidence, not a real invoice.",
        evidence_ref="fixture:synthetic-stub", expected_version=0)


def crash(root, rid, media_path, now, mode):
    graph, service = reopen(root)
    aid = service.saved_offer(rid).purchases[0].attempt

    def verify_open_send_fence():
        # A real settlement path runs *inside* the simulated transport call.
        # It must acquire and release the account mutex normally, but cannot
        # borrow the reserve from an irrevocably opened invocation.
        try:
            settle_fixture(service.ledger, aid)
        except Conflict as error:
            if "offline submission is in progress" in str(error):
                return
            raise
        raise AssertionError("The in-progress submission lost its held reserve")

    fixture = service.worker(rid, transport=FixtureTransport(root, media_path, lose_reply=mode == "no_receipt",
                             at_send=verify_open_send_fence),
        credential_version=COMPARISON_FIXTURE.credential_version, clock=lambda: now)
    if mode != "no_receipt":
        original = service.ledger.record_outcome

        def stop_after_receipt(attempt_id, *, state, receipt_ref=None):
            if state == "accepted":
                # This hook is entered only after real ProviderJournal.acknowledge
                # commits, before the ledger (and graph) can consume the receipt.
                os._exit(EXIT_SAVED)
            return original(attempt_id, state=state, receipt_ref=receipt_ref)

        service.ledger.record_outcome = stop_after_receipt
    worker = workspace(graph, fixture)
    for _ in range(8):
        offline_tick(worker)
    raise AssertionError("Did not reach original dispatch crash boundary")


class WorkspaceReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.media_temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.media_temp.cleanup)
        cls.media = Path(cls.media_temp.name) / "motion.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
            "testsrc2=size=720x1280:rate=24:duration=15", "-c:v", "libx264", "-preset", "ultrafast",
            "-crf", "32", "-threads", "2", "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart", str(cls.media)],
            check=True, timeout=40, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        cls.media_sha = hashlib.sha256(cls.media.read_bytes()).hexdigest()

    def prepare(self, *, legacy_offer=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        graph, service = reopen(root)
        manifest = fixture_manifest(2)
        manifest["shots"] = manifest["shots"][:1]
        manifest["events"] = manifest["events"][:1]
        manifest["scenes"][0]["event_ids"] = [manifest["events"][0]["id"]]
        manifest["shots"][0]["generation"]["duration_frames"] = 450
        manifest["timeline"]["video"] = manifest["timeline"]["video"][:1]
        manifest["timeline"]["video"][0]["duration_frames"] = 450
        manifest["audio"][0]["planned_duration_frames"] = 450
        manifest["timeline"]["audio"][0]["duration_frames"] = 450
        manifest["timeline"]["duration_frames"] = 450
        manifest["duration_policy"]["target_frames"] = 450
        result = compile_execution(canonical(manifest), scope=graph.scope, capabilities=offline_profiles())
        self.assertTrue(result.valid, result.issues)
        rid = graph.create(result.revision, request_id="provider_receipt_fixture")
        if legacy_offer:
            service = PlanAdmission(graph, COMPARISON_FIXTURE)
        offer = service.preview(rid, run_cap_cents=500)
        service.reserve(offer, approved_digest=offer.fingerprint, approved_cents=offer.maximum_cents)
        return root, rid, offer

    def run_crash(self, root, rid, now, mode):
        child = multiprocessing.get_context("spawn").Process(target=crash, args=(root, rid, self.media, now, mode))
        child.start()
        try:
            child.join(40)
            self.assertEqual(child.exitcode, EXIT_LOST if mode == "no_receipt" else EXIT_SAVED)
        finally:
            if child.is_alive():
                child.kill()
                child.join(10)
            child.close()

    @staticmethod
    def calls(root):
        log = root / "fixture-wire.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def recovery_worker(self, root, rid, now, pin=COMPARISON_FIXTURE.credential_version):
        graph, service = reopen(root)
        fixture = service.worker(rid, transport=FixtureTransport(root, self.media), credential_version=pin, clock=lambda: now)
        return graph, service, fixture, workspace(graph, fixture)

    def assert_original_charge_hold(self, service, offer, *, accepted):
        purchase, = offer.purchases
        rows = service.ledger.inspect()
        row, = rows
        self.assertEqual(row["attempt_id"], purchase.attempt)
        self.assertEqual(row["ceiling"], offer.maximum_cents)
        self.assertEqual(row["disposition"], "reserved")
        self.assertEqual(row["state"], "accepted" if accepted else "uncertain")
        events = service.ledger.inspect(purchase.attempt)["audit"]
        self.assertEqual([r["action"] for r in events].count("dispatch"), 1)
        self.assertEqual([r["action"] for r in events].count("accepted"), int(accepted))

    @staticmethod
    def node(graph, rid, kind):
        return next(n for n in graph.get_run(rid)["nodes"] if n["kind"] == kind)

    def test_journal_receipt_survives_process_exit_and_delivers_the_original_asset_to_timeline(self):
        root, rid, offer = self.prepare()
        now = time.time()
        self.run_crash(root, rid, now, "receipt")
        graph, service, fixture, worker = self.recovery_worker(root, rid, now + 10)
        self.assertEqual(self.node(graph, rid, "video")["state"], "dispatching")
        self.assertEqual(fixture.journal._row(fixture.aid)["receipt"], RECEIPT)
        self.assertEqual(service.ledger.inspect(fixture.aid)["state"], "dispatching")
        with self.assertRaisesRegex(Conflict, "offline submission is in progress"):
            settle_fixture(service.ledger, fixture.aid)
        self.assertEqual([r["method"] for r in self.calls(root)], ["POST"])
        for _ in range(7):
            if self.node(graph, rid, "timeline")["state"] == "done":
                break
            self.assertTrue(offline_tick(worker))
        timeline = self.node(graph, rid, "timeline")
        self.assertEqual(timeline["state"], "done")
        asset_id = self.node(graph, rid, "video")["asset_revision_id"]
        status = fixture.journal.public(fixture.aid)
        self.assertEqual(status["asset_revision_id"], asset_id)
        self.assertEqual((status["dispatch_count"], status["poll_count"], status["file_poll_count"],
                          status["download_count"]), (1, 1, 1, 1))
        assets = AssetStore(graph)
        asset = assets.get(asset_id)
        self.assertEqual((asset.sha256, asset.metadata["frame_count"], asset.metadata["fps_num"]),
                         (self.media_sha, 360, 24))
        self.assertEqual(asset.metadata["provider_request_digest"], offer.purchases[0].quote.request_digest)
        output = json.loads(assets.path(assets.get(timeline["asset_revision_id"]), verify=True).read_bytes())
        self.assertEqual(output["video"][0]["asset_revision_id"], asset.revision_id)
        self.assertEqual(output["video"][0]["duration_frames"], 450)
        self.assertIn("NORMALIZE_FRAME_RATE", [d["code"] for d in output["diagnostics"]])
        graph, service, fixture, worker = self.recovery_worker(root, rid, now + 20, pin=None)
        with graph.tx(False) as cx:
            attempted, = cx.execute("SELECT id,state,receipt,asset_revision_id FROM v3_attempts "
                                    "WHERE run_id=? AND node_id=?", (rid, asset.producer_node_id)).fetchall()
            producer = cx.execute("SELECT producer_attempt_id FROM v3_assets WHERE revision_id=?",
                                  (asset.revision_id,)).fetchone()[0]
            self.assertEqual(tuple(attempted), (producer, "completed", RECEIPT, asset.revision_id))
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_assets WHERE kind='video'").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_provider_events WHERE kind='asset_saved'").fetchone()[0], 1)
        self.assertEqual(fixture.adapter.download(fixture.aid)["asset_revision_id"], asset.revision_id)
        calls = self.calls(root)
        self.assertEqual([(r["method"], r["url"]) for r in calls], [
            ("POST", INTERACTIONS), ("GET", INTERACTIONS + "/" + RECEIPT),
            ("GET", FILE), ("GET", FILE + ":download?alt=media")])
        self.assertTrue(all(not r["redirects"] and r["bound"] > 0 for r in calls))
        self.assertEqual({r["pin"] for r in calls}, {COMPARISON_FIXTURE.credential_version})
        self.assertEqual(calls[0]["body_sha256"], hashlib.sha256(fixture.request.body_json.encode()).hexdigest())
        self.assert_original_charge_hold(service, offer, accepted=True)
        audit = service.ledger.inspect(fixture.aid)["audit"]
        fences = [(row["action"], row["evidence_ref"]) for row in audit if row["action"].startswith("worker_send_")]
        self.assertEqual([action for action, _ in fences], ["worker_send_started", "worker_send_closed"])
        self.assertEqual(fences[0][1], fences[1][1])

    def test_lost_receipt_never_resubmits_and_reconciliation_hold_survives_reopen(self):
        root, rid, offer = self.prepare()
        now = time.time()
        self.run_crash(root, rid, now, "no_receipt")
        for then in (now + 10, now + 1000):
            graph, service, fixture, worker = self.recovery_worker(root, rid, then)
            self.assertFalse(offline_tick(worker))
            self.assertFalse(graph.get_run(rid)["actions"]["resume"])
            self.assertEqual(graph.get_run(rid)["state"], "hold")
            self.assertEqual(self.node(graph, rid, "video")["state"], "uncertain")
            self.assertIn("reconciliation is required", graph.get_run(rid)["public_error"])
            self.assertIsNone(fixture.journal._row(fixture.aid)["receipt"])
            self.assert_original_charge_hold(service, offer, accepted=False)
        self.assertEqual([r["method"] for r in self.calls(root)], ["POST"])

    def test_known_receipt_without_original_bound_credential_performs_no_reads(self):
        root, rid, offer = self.prepare()
        now = time.time()
        self.run_crash(root, rid, now, "receipt")
        graph, service, fixture, worker = self.recovery_worker(root, rid, now + 10, pin="a-different-fixture-pin")
        offline_tick(worker)
        self.assertEqual(self.node(graph, rid, "video")["state"], "accepted")
        self.assertIn("CREDENTIAL_PIN_MISMATCH", graph.get_run(rid)["public_error"])
        self.assertEqual(fixture.journal.public(fixture.aid)["poll_count"], 0)
        self.assertEqual(self.poll_claims(graph, rid), 0)
        self.assert_original_charge_hold(service, offer, accepted=True)
        self.assertEqual([r["method"] for r in self.calls(root)], ["POST"])

    def test_post_commit_quote_fence_denies_transport_and_never_reopens_intent(self):
        root, rid, offer = self.prepare()
        now = time.time()
        graph, service, fixture, worker = self.recovery_worker(root, rid, now)
        original = service._begin_fixture

        def expire_after_opening(*args, **kwargs):
            started = original(*args, **kwargs)
            service._read_schedule = lambda: None  # trusted tariff evidence no longer available
            return started

        service._begin_fixture = expire_after_opening
        for _ in range(7):
            if self.node(graph, rid, "video")["state"] == "uncertain":
                break
            self.assertTrue(offline_tick(worker))
        self.assertEqual(self.node(graph, rid, "video")["state"], "uncertain")
        self.assertEqual(self.calls(root), [])
        graph, service, fixture, worker = self.recovery_worker(root, rid, now + 7)
        self.assertFalse(offline_tick(worker))
        self.assert_original_charge_hold(service, offer, accepted=False)
        self.assertEqual(self.calls(root), [])

    def test_pre_send_cancel_or_settlement_wins_without_a_post(self):
        for operation in ("cancel", "settle"):
            with self.subTest(operation=operation):
                root, rid, offer = self.prepare()
                now = time.time()
                graph, service, fixture, worker = self.recovery_worker(root, rid, now)
                original = service._begin_fixture

                def race_after_opening(*args, **kwargs):
                    started = original(*args, **kwargs)
                    if operation == "cancel":
                        graph.cancel(rid)
                    else:
                        settle_fixture(service.ledger, fixture.aid)
                    return started

                service._begin_fixture = race_after_opening
                for _ in range(7):
                    if self.node(graph, rid, "video")["state"] == "uncertain":
                        break
                    self.assertTrue(offline_tick(worker))
                self.assertEqual(self.node(graph, rid, "video")["state"], "uncertain")
                self.assertEqual(self.calls(root), [])
                graph, service, fixture, worker = self.recovery_worker(root, rid, now + 10)
                self.assertFalse(offline_tick(worker))
                financial = service.ledger.inspect(fixture.aid)
                self.assertNotIn("worker_send_started", [event["action"] for event in financial["audit"]])
                if operation == "cancel":
                    self.assertTrue(graph.get_run(rid)["cancel_requested"])
                    self.assert_original_charge_hold(service, offer, accepted=False)
                else:
                    self.assertEqual((financial["state"], financial["ceiling"]), ("released", 0))
                    self.assertEqual(graph.get_run(rid)["state"], "hold")
                self.assertEqual(self.calls(root), [])

    def test_receipt_missing_or_disagreeing_with_opening_evidence_does_not_advance(self):
        for mode in ("early", "mismatch"):
            with self.subTest(mode=mode):
                root, rid, _ = self.prepare()
                now = time.time()
                if mode == "mismatch":
                    self.run_crash(root, rid, now, "no_receipt")
                graph, service, fixture, worker = self.recovery_worker(root, rid, now + 10)
                receipt_hash = hashlib.sha256(RECEIPT.encode()).hexdigest()
                response_digest = "1" * 64  # synthetic; not a captured provider response

                def inconsistent_restore(cx):
                    # Simulate a disposable partially-restored journal record,
                    # never an alternative endpoint or application dispatch.
                    fixture.journal._event(cx, fixture.aid, "receipt",
                        {"receipt_digest": receipt_hash, "response_digest": response_digest})
                    cx.execute("UPDATE v3_provider_attempts SET receipt=? WHERE attempt_id=?",
                               (RECEIPT, fixture.aid))

                if mode == "early":
                    original = service._begin_fixture

                    def restore_before_fence(*args, **kwargs):
                        started = original(*args, **kwargs)
                        with graph.tx() as cx:
                            inconsistent_restore(cx)
                        return started

                    service._begin_fixture = restore_before_fence
                    for _ in range(7):
                        if self.node(graph, rid, "video")["state"] == "uncertain":
                            break
                        self.assertTrue(offline_tick(worker))
                    graph, service, fixture, worker = self.recovery_worker(root, rid, now + 20)
                else:
                    with graph.tx() as cx:
                        inconsistent_restore(cx)
                        binding, _ = service.ledger._worker_send_evidence(cx, fixture.aid)
                        fixture.journal._event(cx, fixture.aid, "worker_receipt", {"opening": binding,
                            "receipt_digest": "2" * 64, "response_digest": response_digest})
                self.assertFalse(offline_tick(worker))
                self.assertEqual(self.node(graph, rid, "video")["state"], "uncertain")
                self.assertIn("RECEIPT_EVIDENCE_INVALID", graph.get_run(rid)["public_error"])
                self.assertFalse(graph.get_run(rid)["actions"]["resume"])
                financial = service.ledger.inspect(fixture.aid)
                self.assertEqual(financial["disposition"], "reserved")
                self.assertNotIn("accepted", [item["action"] for item in financial["audit"]])
                self.assertEqual([r["method"] for r in self.calls(root)], ["POST"] if mode == "mismatch" else [])

    @staticmethod
    def poll_claims(graph, rid):
        with graph.tx(False) as cx:
            return cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND kind='poll_claim'",
                              (rid,)).fetchone()[0]

    def test_two_sixty_second_retry_after_windows_do_not_consume_graph_claims(self):
        root, rid, offer = self.prepare()
        now = time.time()
        offset = 0

        def rebuild():
            graph, service = reopen(root)
            fixture = service.worker(rid, transport=FixtureTransport(root, self.media, rate_limits=2),
                credential_version=COMPARISON_FIXTURE.credential_version, clock=lambda: now + offset)
            return graph, service, fixture, workspace(graph, fixture)

        def tick_at(seconds):
            nonlocal offset
            offset = seconds
            with patch("cutline.v3.store.time.time", return_value=now + seconds):
                return offline_tick(worker)

        graph, service, fixture, worker = rebuild()
        self.assertTrue(tick_at(0))  # one original POST
        self.assertEqual(self.poll_claims(graph, rid), 0)
        for expected, due, early in ((1, 6, (8, 11, 16, 25, 42, 65)), (2, 66, (68, 75, 90, 104, 125))):
            tick_at(due)
            self.assertEqual(self.poll_claims(graph, rid), expected)
            count = len(self.calls(root))
            graph, service, fixture, worker = rebuild()
            for second in early:
                tick_at(second)
                self.assertEqual(self.poll_claims(graph, rid), expected)
                self.assertEqual(fixture.journal.public(fixture.aid)["poll_count"], expected)
                self.assertEqual(len(self.calls(root)), count)
            self.assertFalse(graph.get_run(rid)["actions"]["resume"])
        tick_at(126)
        self.assertEqual(self.poll_claims(graph, rid), 3)
        self.assertEqual(self.node(graph, rid, "video")["state"], "done")
        self.assertEqual([call["method"] for call in self.calls(root)], ["POST", "GET", "GET", "GET", "GET", "GET"])
        self.assert_original_charge_hold(service, offer, accepted=True)

    def test_terminal_failure_is_a_typed_hold_and_does_not_claim_again(self):
        root, rid, offer = self.prepare()
        now = time.time()
        self.run_crash(root, rid, now, "receipt")
        for index in range(3):
            graph, service = reopen(root)
            fixture = service.worker(rid, transport=FixtureTransport(root, self.media, terminal="failed"),
                credential_version=COMPARISON_FIXTURE.credential_version, clock=lambda: now + 10 + index)
            offline_tick(workspace(graph, fixture))
        run = graph.get_run(rid)
        self.assertIn("PROVIDER_JOB_FAILED", run["public_error"])
        self.assertEqual(run["state"], "hold")
        self.assertFalse(run["actions"]["resume"])
        self.assertNotIn("private fixture error detail", canonical(run))
        self.assertNotIn(RECEIPT, canonical(run))
        self.assertFalse(self.node(graph, rid, "video")["asset_revision_id"])
        self.assertEqual([call["method"] for call in self.calls(root)], ["POST", "GET"])
        self.assertEqual(self.poll_claims(graph, rid), 1)
        self.assert_original_charge_hold(service, offer, accepted=True)

    def test_old_quote_cannot_silently_open_the_receipt_lane(self):
        root, rid, _ = self.prepare(legacy_offer=True)
        graph, service = reopen(root)
        with self.assertRaises(Conflict):
            service.worker(rid, transport=FixtureTransport(root, self.media), credential_version=None)
        self.assertFalse(offline_tick(workspace(graph)))
        self.assertEqual(self.calls(root), [])

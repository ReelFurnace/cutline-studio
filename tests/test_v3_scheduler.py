"""#75: real SQLite state, real Worker, synthetic purchases, no live transport.

Opaque byte fixtures isolate scheduling from FFmpeg tests in test_v3_media.
The subprocess exits *after* real durable calls; no status is mocked.
"""
from contextlib import contextmanager
from dataclasses import replace
import multiprocessing
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.plan_admission import COMPARISON_FIXTURE, PlanAdmission
from cutline.v3.registry import offline_profiles
from cutline.v3.store import POLL_DELAYS, V3Store
from cutline.v3.worker import OperationAccepted, OperationPending, Worker
from cutline.workspaces import Workspaces
from tools.v3_render_fixture import fixture_manifest


def reopen(root):
    graph = V3Store(Workspaces(Store(root)).store("default"), TrustedScope("offline_owner", "default"))
    return graph, PlanAdmission(graph, COMPARISON_FIXTURE)


def revision(graph, count):
    data = fixture_manifest(count, speech_metadata={"sample_count": 160000, "sample_rate": 16000})
    for shot in data["shots"]:
        shot["depends_on"] = ["voice"]
    if count == 7:
        # Shared immutable input, fork, then a second hop. 4–6 are independent.
        for index, source in ((1, 0), (2, 0), (3, 1)):
            data["shots"][index]["depends_on"].append(f"shot_{source}")
    result = compile_execution(canonical(data), scope=graph.scope, capabilities=offline_profiles())
    if not result.valid:
        raise AssertionError(result.issues)
    return result.revision


def deliver(ctx, destination):
    destination.write_bytes(("offline:" + ctx.node.node_id).encode())
    if ctx.node.kind == "audio":
        return {"sample_count": 160000, "sample_rate": 16000, "sample_width": 2, "channels": 1}
    if ctx.node.artifact_kind == "video":
        frames = ctx.node.request["shot"]["generation"]["duration_frames"] if ctx.node.kind == "video" else 720
        return {"frame_count": frames, "fps_num": 30, "fps_den": 1, "width": 720, "height": 1280,
                "duration_num": frames, "duration_den": 30}
    return {"schema_version": "synthetic.scheduler.v1"}


def crash_worker(root, rid, boundary):
    _, service = reopen(root)
    offer = service.saved_offer(rid)

    def stop():
        os._exit(75)

    def log(event):
        with (root / "io.log").open("a") as file:
            print(event, file=file)

    def submit(ctx, destination):
        log("submit")
        if boundary == "response_lost":
            stop()
        if boundary.endswith("_async"):
            raise OperationAccepted("original_operation")
        return deliver(ctx, destination)

    def poll(ctx, destination):
        log(ctx.claim.receipt)
        if boundary == "io_async":
            stop()
        return deliver(ctx, destination)

    worker = service.fixture_worker(offer, handlers={"audio": submit}, poll_handlers={"audio": poll})
    target, method = {
        "claim": (worker.store, "claim_next"), "intent": (service, "begin_fixture"),
        "ledger": (service.ledger, "record_outcome"), "receipt": (worker.store, "accept_fixture"),
        "poll": (worker.store, "claim_next"), "publish": (os, "link"), "asset": (worker.assets, "ingest"),
        "complete": (worker.store, "complete")
    }.get(boundary.split("_")[0], (None, None))
    if target:
        original = getattr(target, method)

        def interrupt(*args, **kwargs):
            result = original(*args, **kwargs)
            if boundary != "poll_async" or result.state == "accepted":
                stop()
            return result

        setattr(target, method, interrupt)
    worker.tick(offer.run_id)
    if boundary.endswith("_async"):
        worker.tick(offer.run_id)
    raise AssertionError("did not reach boundary " + boundary)


class SchedulerTests(unittest.TestCase):
    @contextmanager
    def plan(self, count=4):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph, service = reopen(root)
            rid = graph.create(revision(graph, count), request_id="fixture")
            offer = service.preview(rid, run_cap_cents=500)
            service.reserve(offer, approved_digest=offer.fingerprint, approved_cents=offer.maximum_cents)
            self.assertEqual(offer.maximum_cents, 262)
            yield root, graph, service, offer

    def assertExposure(self, service, offer):
        rows = service.ledger.inspect()
        self.assertEqual(len(rows), len(offer.purchases))
        self.assertEqual(sum(row["ceiling"] for row in rows), offer.maximum_cents)
        events = service.ledger.inspect(offer.purchases[-1].attempt)["audit"]
        self.assertEqual([e["action"] for e in events].count("dispatch"), 1)

    def test_process_exit_before_and_after_durable_worker_boundaries(self):
        for case in ("claim", "intent", "response_lost", "ledger_sync", "ledger_async", "receipt_async",
                     "poll_async", "io_async", "publish_sync", "publish_async", "asset_sync", "asset_async",
                     "complete_sync", "complete_async"):
            with self.subTest(boundary=case), self.plan() as (root, _, _, offer):
                rid = offer.run_id
                child = multiprocessing.get_context("spawn").Process(target=crash_worker, args=(root, rid, case))
                child.start()
                child.join(25)
                if child.is_alive():
                    child.terminate()
                    child.join(5)
                    self.fail("worker did not reach the expected boundary")
                self.assertEqual(child.exitcode, 75)
                graph, service = reopen(root)
                offer = service.saved_offer(rid)
                self.assertTrue(service.reserve(offer, approved_digest=offer.fingerprint,
                                                approved_cents=offer.maximum_cents)["replayed"])
                # Even a generic restart sweep must not lose the reserved receipt.
                self.assertFalse(Worker(graph, handlers={}).tick(rid))
                calls = []

                def submit(ctx, destination):
                    calls.append("submit")
                    return deliver(ctx, destination)

                def poll(ctx, destination):
                    calls.append(ctx.claim.receipt)
                    return deliver(ctx, destination)

                worker = service.fixture_worker(offer, handlers={"audio": submit}, poll_handlers={"audio": poll})
                if not case.startswith("complete"):
                    with patch("cutline.v3.store.time.time", return_value=time.time() + 32):
                        worker.tick(rid)
                external = (root / "io.log").read_text().splitlines() if (root / "io.log").exists() else []
                self.assertEqual((calls + external).count("submit"), int(case != "intent"))
                self.assertExposure(service, offer)
                if case in ("intent", "response_lost", "ledger_sync", "publish_sync"):
                    with patch("cutline.v3.store.time.time", return_value=time.time() + 86400):
                        self.assertFalse(worker.tick(rid))
                    self.assertEqual(graph.get_run(rid)["state"], "hold")
                    self.assertEqual(graph.get_run(rid)["nodes"][4]["state"], "uncertain")
                    self.assertFalse(graph.get_run(rid)["actions"]["resume"])
                    self.assertEqual(calls, [])
                else:
                    expected = (["submit"] if case == "claim" else ["original_operation"] if
                                case in ("ledger_async", "receipt_async", "poll_async", "io_async", "publish_async")
                                else [])
                    self.assertEqual(calls, expected)
                    self.assertTrue(graph.artifact_for_run(rid, "voice"))
                    with graph.tx(False) as cx:
                        self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts WHERE transport="
                                                   "'synthetic_offline'").fetchone()[0], 1)

    def test_worker_dependency_matrix_and_read_only_replacement_impact(self):
        for count in (2, 4, 7):
            with self.subTest(shots=count), self.plan(count) as (_, graph, service, offer):
                seen = {}

                def handle(ctx, destination):
                    seen[ctx.node.node_id] = {k: v.revision_id for k, v in ctx.inputs.items()}
                    return deliver(ctx, destination)

                worker = service.fixture_worker(offer, handlers={kind: handle for kind in
                                                 ("audio", "video", "timeline", "render", "captions", "verify")})
                worker.run_until_idle(offer.run_id)
                run = graph.get_run(offer.run_id)
                self.assertEqual(run["state"], "review")
                self.assertFalse(run["production_qualified"])
                self.assertEqual(run["attempt_count"], count + 6)
                assets = graph.completed_assets(offer.run_id)
                self.assertTrue(assets["quiet"])
                self.assertTrue(all(seen[f"video:shot_{i}"]["voice"] == assets["voice"] for i in range(count)))
                self.assertExposure(service, offer)
                if count == 7:
                    for n in (1, 2, 3):
                        self.assertEqual(seen[f"video:shot_{n}"]["shot_0"], assets["shot_0"])
                    before = service.ledger.inspect()
                    impact = service.replacement_impact(offer, node_id="video:shot_0", asset_revision_id=assets["shot_0"])
                    self.assertEqual(impact["invalidated"], [f"video:shot_{n}" for n in range(4)] +
                                     ["compile:timeline", "render:video", "render:captions", "verify:export"])
                    self.assertEqual(impact["unaffected_purchases"],
                                     ["audio:voice", "video:shot_4", "video:shot_5", "video:shot_6"])
                    self.assertEqual(impact["retained_cents"], 262)
                    self.assertFalse(impact["provider_dispatch_authorized"])
                    with self.assertRaises(Conflict):
                        service.replacement_impact(offer, node_id="video:shot_0", asset_revision_id=assets["shot_1"])
                    self.assertEqual(graph.get_run(offer.run_id), run)
                    self.assertEqual(graph.completed_assets(offer.run_id), assets)
                    self.assertEqual(service.ledger.inspect(), before)

    def test_cancel_during_io_reopens_for_only_original_receipt_and_fences_old_claim(self):
        with self.plan() as (root, graph, service, offer):
            calls = []

            def submit(ctx, destination):
                calls.append(ctx.claim)
                graph.cancel(offer.run_id)
                raise OperationAccepted("stop_requested")

            worker = service.fixture_worker(offer, handlers={"audio": submit})
            self.assertTrue(worker.tick(offer.run_id))
            graph, service = reopen(root)
            self.assertFalse(graph.get_run(offer.run_id)["actions"]["resume"])
            with self.assertRaises(Conflict):
                graph.fail(calls[0])

            def poll(ctx, destination):
                calls.append(ctx.claim)
                return deliver(ctx, destination)

            worker = service.fixture_worker(offer, handlers={"audio": submit}, poll_handlers={"audio": poll})
            self.assertTrue(worker.tick(offer.run_id))
            self.assertFalse(worker.tick(offer.run_id))
            run = graph.get_run(offer.run_id)
            self.assertEqual(run["state"], "cancelled")
            self.assertEqual(calls[0].attempt_id, calls[1].attempt_id)
            self.assertEqual(calls[1].receipt, "stop_requested")
            self.assertEqual(len(calls), 2)
            self.assertTrue(all(n["state"] == "cancelled" for n in run["nodes"] if n["kind"] != "audio"))
            with self.assertRaises(Conflict):
                graph.complete(calls[1], graph.artifact_for_run(offer.run_id, "voice"))
            self.assertExposure(service, offer)

    def test_poll_restart_fences_expired_worker_during_backoff(self):
        with self.plan() as (root, graph, service, offer):
            class Crash(BaseException):
                pass

            polls = []

            def submit(ctx, destination):
                raise OperationAccepted("one_saved_operation")

            def poll(ctx, destination):
                polls.append(ctx.claim)
                raise Crash()

            rid = offer.run_id
            worker = service.fixture_worker(offer, handlers={"audio": submit}, poll_handlers={"audio": poll})
            self.assertTrue(worker.tick(rid))
            with patch("cutline.v3.store.time.time", return_value=int(time.time())):
                with self.assertRaises(Crash):
                    worker.tick(rid)
                graph, service = reopen(root)
                # No compatible poller and the next deadline hasn't arrived.
                self.assertFalse(Worker(graph, handlers={}).tick(rid))
                with self.assertRaises(Conflict):
                    graph.fail(polls[0])
            self.assertFalse(graph.get_run(rid)["actions"]["resume"])
            self.assertExposure(service, offer)

    def test_pre_upgrade_bare_poll_token_retires_once_during_backoff(self):
        with self.plan() as (root, graph, service, offer):
            def submit(ctx, destination):
                raise OperationAccepted("original_operation")

            rid = offer.run_id
            worker = service.fixture_worker(offer, handlers={"audio": submit})
            self.assertTrue(worker.tick(rid))
            active = worker.store.claim_next(rid, accepted_kinds=("audio",))
            # Recreate the 5d3c52e1 representation after a poll registered
            # bytes, but before it committed the graph completion.
            previous = replace(active, token=active.token.removeprefix("poll:"))
            self.assertEqual(len(previous.token), 32)
            with graph.tx() as cx:
                cx.execute("UPDATE v3_attempts SET claim_token=? WHERE id=?", (previous.token, previous.attempt_id))
                cx.execute("UPDATE v3_nodes SET claim_token=? WHERE run_id=? AND node_id=?",
                           (previous.token, rid, previous.node_id))
                cx.execute("UPDATE v3_runs SET state='running',public_error=NULL WHERE id=?", (rid,))
            source = root / "voice-output"
            source.write_bytes(b"private synthetic recording")
            saved = AssetStore(graph).ingest(source, asset_id="voice", kind="audio",
                metadata={"sample_count": 160000, "sample_rate": 16000, "sample_width": 2, "channels": 1},
                provenance="synthetic_offline", producer_node_id=previous.node_id,
                producer_attempt_id=previous.attempt_id)
            before = service.ledger.inspect()
            graph, service = reopen(root)
            generic = Worker(graph, handlers={})
            self.assertFalse(generic.tick(rid))
            parked = graph.get_run(rid)
            self.assertEqual(parked["state"], "hold")
            self.assertFalse(generic.tick(rid))
            self.assertEqual(graph.get_run(rid), parked)
            with self.assertRaises(Conflict):
                graph.complete(previous, saved.revision_id)
            with self.assertRaises(Conflict):
                graph.fail(previous)
            self.assertTrue(service.fixture_worker(offer, handlers={}).tick(rid))
            self.assertEqual(graph.artifact_for_run(rid, "voice"), saved.revision_id)
            self.assertEqual(service.ledger.inspect(), before)
            self.assertExposure(service, offer)

    def test_cold_start_reconstructs_only_the_original_expired_offer(self):
        with self.plan() as (root, graph, service, offer):
            def submit(ctx, destination):
                raise OperationAccepted("op_after_restart")

            calls = []

            def poll(ctx, destination):
                calls.append(ctx.claim.receipt)
                return deliver(ctx, destination)

            rid, fingerprint, expiry = offer.run_id, offer.fingerprint, offer.created_at + 600
            self.assertTrue(service.fixture_worker(offer, handlers={"audio": submit}).tick(rid))
            before = service.ledger.inspect()
            graph, service = reopen(root)
            with patch("cutline.v3.store.time.time", return_value=expiry + 1):
                self.assertNotEqual(service.preview(rid, run_cap_cents=500).fingerprint, fingerprint)
                other = PlanAdmission(graph, replace(COMPARISON_FIXTURE, credential_version="different-pin"))
                with self.assertRaises(Conflict):
                    other.saved_offer(rid)
                with self.assertRaises(Conflict):
                    service.saved_offer("no-such-run")
                saved = service.saved_offer(rid)
                self.assertEqual(saved.fingerprint, fingerprint)
                worker = service.fixture_worker(saved, handlers={"video": submit}, poll_handlers={"audio": poll})
                self.assertTrue(worker.tick(rid))
                self.assertFalse(worker.tick(rid))
                self.assertIn("expired", graph.get_run(rid)["public_error"])
                self.assertEqual(graph.get_run(rid)["attempt_count"], 1)
            self.assertEqual(calls, ["op_after_restart"])
            self.assertEqual(service.ledger.inspect(), before)
            self.assertExposure(service, saved)

    def test_poll_delay_straddling_whole_second_survives_restart(self):
        with self.plan() as (root, graph, service, offer):
            calls = []

            def submit(ctx, destination):
                raise OperationAccepted("bounded_poll")

            def poll(ctx, destination):
                calls.append(ctx.claim.receipt)
                raise OperationPending()

            rid = offer.run_id
            worker = service.fixture_worker(offer, handlers={"audio": submit}, poll_handlers={"audio": poll})
            self.assertTrue(worker.tick(rid))
            now = int(time.time())
            with patch("cutline.v3.store.time.time", return_value=now + 0.99):
                self.assertFalse(worker.tick(rid))
            graph, service = reopen(root)
            worker = service.fixture_worker(offer, handlers={}, poll_handlers={"audio": poll})
            with patch("cutline.v3.store.time.time", return_value=now + 1.01):
                worker.run_until_idle(rid)
                self.assertEqual(calls, ["bounded_poll"])
            with patch("cutline.v3.store.time.time", return_value=now + 2):
                self.assertFalse(worker.tick(rid))
                self.assertEqual(calls, ["bounded_poll", "bounded_poll"])
            self.assertExposure(service, offer)

    def test_unpollable_callback_reference_does_not_become_an_accepted_ledger_receipt(self):
        with self.plan() as (_, graph, service, offer):
            calls = []

            def submit(ctx, destination):
                calls.append("submit")
                raise OperationAccepted("operations/qa_sync_123")

            worker = service.fixture_worker(offer, handlers={"audio": submit}, poll_handlers={"audio": submit})
            worker.run_until_idle(offer.run_id)
            self.assertEqual(calls, ["submit"])
            self.assertEqual(graph.get_run(offer.run_id)["nodes"][4]["state"], "uncertain")
            self.assertEqual(service.ledger.inspect(offer.purchases[-1].attempt)["state"], "uncertain")
            self.assertExposure(service, offer)

    def test_poll_claims_survive_restart_without_hot_loop_or_second_purchase(self):
        with self.plan() as (root, graph, service, offer):
            calls = []

            def submit(ctx, destination):
                calls.append(ctx.claim)
                raise OperationAccepted("pending_operation")

            def poll(ctx, destination):
                calls.append(ctx.claim)
                if len(calls) % 2:
                    raise RuntimeError("synthetic read unavailable")
                raise OperationPending()

            rid = offer.run_id
            self.assertTrue(service.fixture_worker(offer, handlers={"audio": submit}).tick(rid))
            now = int(time.time())
            for index, delay in enumerate(POLL_DELAYS):
                graph, service = reopen(root)
                worker = service.fixture_worker(offer, handlers={"audio": submit}, poll_handlers={"audio": poll})
                now += delay + 1
                with patch("cutline.v3.store.time.time", return_value=now):
                    worker.tick(rid)
                    self.assertEqual(len(calls), index + 2)
                    worker.run_until_idle(rid)
                    self.assertEqual(len(calls), index + 2)
                    self.assertIn("quiet", graph.completed_assets(rid))
                    self.assertEqual(len(graph.completed_assets(rid)), 1)
                    with self.assertRaises(Conflict):
                        graph.fail(calls[-1])
            with patch("cutline.v3.store.time.time", return_value=now + 600):
                self.assertFalse(worker.tick(rid))
            self.assertEqual(len({claim.attempt_id for claim in calls}), 1)
            self.assertIn("RECOVERY_LIMIT_REACHED", graph.get_run(rid)["nodes"][4]["reason"])
            self.assertExposure(service, offer)

    def test_round_robin_across_restarts_and_corrupt_delivery_preserves_purchases(self):
        with self.plan() as (root, graph, service, offer):
            ids = [graph.create(revision(graph, 2), request_id=f"local-{i}") for i in (1, 2)]
            for rid in ids * 2:
                graph, _ = reopen(root)
                before = graph.get_run(rid)["attempt_count"]
                self.assertTrue(Worker(graph, handlers={"video": deliver, "audio": deliver}).tick())
                self.assertEqual(graph.get_run(rid)["attempt_count"], before + 1)
            worker = service.fixture_worker(offer, handlers={"audio": deliver, "video": deliver})
            self.assertTrue(worker.tick(offer.run_id))
            original = graph.artifact_for_run(offer.run_id, "voice")
            assets = AssetStore(graph)
            assets.path(assets.get(original)).write_bytes(b"corrupt")
            self.assertTrue(worker.tick(offer.run_id))
            self.assertEqual(graph.get_run(offer.run_id)["state"], "hold")
            self.assertEqual(graph.artifact_for_run(offer.run_id, "voice"), original)
            self.assertExposure(service, offer)
            self.assertEqual([r["state"] for r in service.ledger.inspect()].count("prepared"), 4)

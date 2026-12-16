"""#77: real account/SQLite, claims and offline worker. No Gemini or provider I/O."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import time
import unittest
from unittest.mock import patch
import wave

from cutline.db import Conflict, DAILY_CAP, Store
from cutline.v3.costing import Tariff, digest
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.plan_admission import FixtureSchedule, PlanAdmission
from cutline.v3.registry import offline_profiles
from cutline.v3.request_prices import DOCUMENTED, Units, documented_projection, request_charges
from cutline.v3.store import V3Store
from cutline.v3.worker import OperationAccepted, OperationPending, Worker
from cutline.workspaces import Workspaces
from tools.v3_render_fixture import fixture_manifest
import test_v3_routes as routes


def rate(name, unit, micro, **kwargs):
    return Tariff(name, "rounded-v1", unit, micro, evidence_ref="fixture:rounded-v1", **kwargs)


# Test-only equivalent to #31; the first 10c is speech input, not an unexecuted planner.
PRICES = FixtureSchedule("rounded-v1", "synthetic-pin-1", "synthetic-project",
                         rate("input", "utf8-byte", 100_000, units_per_price=1024, increment=1024),
                         rate("voice", "request", 600_000),
                         rate("prompt-included", "utf8-byte", 0),
                         rate("motion", "second", 80_000),
                         valid_from=0, valid_until=10**12)


def renewed_prices(**terms):
    rates = {name: replace(getattr(PRICES, name), revision="rounded-v2")
             for name in ("speech_input", "speech_output", "video_input", "video_output")}
    return replace(PRICES, revision="rounded-v2", **rates, **terms)


def example(seconds=8, minimum=1350):
    data = fixture_manifest(7, speech_metadata={"sample_count": 160_000, "sample_rate": 16_000})
    data["events"].pop()
    data["scenes"][0]["event_ids"].pop()
    data["shots"].pop()
    data["timeline"]["video"].pop()
    for i, shot in enumerate(data["shots"]):
        shot["depends_on"] = ["voice"]
        shot["generation"]["duration_frames"] = seconds * 30
        data["timeline"]["video"][i].update(duration_frames=225, start_frame=i * 225)
    data["duration_policy"].update(minimum_frames=minimum, target_frames=1350)
    data["timeline"]["duration_frames"] = 1350
    data["audio"][0].update(planned_duration_frames=1200)
    data["audio"][1].update(planned_duration_frames=150)
    data["timeline"]["audio"][0].update(duration_frames=1200)
    data["timeline"]["audio"][1].update(start_frame=1200, duration_frames=150)
    return data


def retimed():
    data = example(9)
    # 48.6 seconds of measured speech plus the original five seconds of silence.
    data["duration_policy"].update(target_frames=1608)
    data["timeline"]["duration_frames"] = 1608
    data["audio"][0].update(planned_duration_frames=1458)
    data["timeline"]["audio"][0].update(duration_frames=1458)
    data["timeline"]["audio"][1].update(start_frame=1458)
    for i, placement in enumerate(data["timeline"]["video"]):
        placement.update(start_frame=268 * i, duration_frames=268)
    return data


class PlanTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "account"
        self.catalog = Workspaces(Store(self.root))
        self.graph, self.service, self.run = self.fresh("default")
        self.offer = self.service.preview(self.run, run_cap_cents=454)
        self.speech = self.offer.purchases[-1]

    def revision(self, graph, manifest):
        compiled = compile_execution(canonical(manifest), scope=graph.scope, capabilities=offline_profiles())
        self.assertTrue(compiled.valid, compiled.issues)
        return compiled.revision

    def fresh(self, ws):
        g = V3Store(self.catalog.store(ws), TrustedScope("offline_owner", ws))
        rid = g.create(self.revision(g, example()), request_id="fixture-plan")
        return g, PlanAdmission(g, PRICES), rid

    def reserve(self, service=None, offer=None):
        target = service or self.service
        plan = offer or self.offer
        return target.reserve(plan, approved_digest=plan.fingerprint, approved_cents=plan.maximum_cents)

    def claim(self):
        graph = V3Store(self.graph.legacy, self.graph.scope, fixture_plan_digest=self.offer.fingerprint)
        return graph.claim_next(self.run)

    def exposure(self):
        return sum(r["ceiling"] for r in self.service.ledger.inspect())

    def settle(self, p, cents):
        self.service.ledger.reconcile(p.attempt, kind="confirmed_charge", evidence_id="invoice",
            evidence_ref="fixture:invoice", actor="qa", amount_cents=cents, billing_at=int(time.time()),
            expected_version=0, reason="Synthetic invoice evidence")

    def test_day_limit_refuses_whole_purchase_before_speech(self):
        self.graph.legacy.reserve_topic_suggestion(DAILY_CAP - 453)
        self.assertEqual(self.offer.public()["account_check"], "required_at_reservation")
        self.assertEqual(self.offer.public()["run_shortfall_cents"], 0)
        with self.assertRaisesRegex(Conflict, "UTC day spending limit is short by 1 cent.*cancel"):
            self.reserve()
        self.assertEqual(self.service.ledger.inspect(), [])
        with self.assertRaisesRegex(Conflict, "complete plan"):
            self.service.fixture_worker(self.offer, handlers={})

    def test_prepared_video_cannot_be_purchased_before_speech(self):
        data = example()
        data["shots"][-1]["depends_on"] = []
        rid = self.graph.create(self.revision(self.graph, data), request_id="unsafe-order")
        with self.assertRaisesRegex(Conflict, "narration measurements"):
            self.service.preview(rid, run_cap_cents=454)

    def test_no_minimum_does_not_fill_envelope_or_ignore_clip_rounding(self):
        rid = self.graph.create(self.revision(self.graph, example(minimum=None)), request_id="automatic")
        offer = self.service.preview(rid, run_cap_cents=500)
        self.assertEqual((offer.maximum_cents, offer.public()["run_shortfall_cents"]), (454, 0))
        self.assertEqual(self.graph.load_revision(rid).manifest["timeline"]["duration_frames"], 1350)
        self.assertEqual(documented_projection(self.graph, rid)["lower_bound_microusd"], 48 * 69_504)

    def test_no_stranded_prerequisites(self):
        for cap in (430, 453):
            plan = self.service.preview(self.run, run_cap_cents=cap)
            self.assertEqual(plan.public()["run_shortfall_cents"], 454 - cap)
            with self.assertRaisesRegex(Conflict, f"{454 - cap} cents"):
                self.reserve(offer=plan)
            self.assertEqual(self.service.ledger.inspect(), [])
        self.assertEqual(self.offer.maximum_cents, 454)
        self.assertFalse(self.reserve()["replayed"])
        self.assertEqual(self.exposure(), 454)
        self.assertTrue(self.reserve(PlanAdmission(self.graph, PRICES))["replayed"])
        self.assertEqual(len(self.service.ledger.inspect()), 7)
        self.assertEqual(self.exposure(), 454)

    def test_speech_worker_and_requote(self):
        self.reserve()
        calls = []

        def handler(context, destination):
            calls.append(context.node.node_id)
            with wave.open(str(destination), "wb") as audio:
                audio.setparams((1, 2, 16_000, 0, "NONE", ""))
                audio.writeframes(b"\0\0" * 777_600)
            return {"sample_count": 777_600, "sample_rate": 16_000, "channels": 1, "sample_width": 2}

        self.assertFalse(Worker(self.graph, handlers={"audio": handler}).tick(self.run))
        self.assertEqual(calls, [])
        worker = self.service.fixture_worker(self.offer, handlers={"audio": handler})
        self.assertTrue(worker.tick(self.run))
        self.assertEqual(calls, ["audio:voice"])
        before = self.graph.completed_assets(self.run)
        self.assertIn("voice", before)
        self.settle(self.speech, 70)
        self.assertEqual(self.graph.get_run(self.run)["state"], "hold")
        self.assertTrue(documented_projection(self.graph, self.run)["requote_required"])
        self.assertFalse(worker.tick(self.run))
        self.assertFalse(self.graph.get_run(self.run)["actions"]["resume"])
        with self.assertRaisesRegex(Conflict, "measured narration"):
            self.service.requote(self.offer, self.revision(self.graph, example(9)))
        timing = retimed()
        self.assertEqual(sum(p["duration_frames"] for p in timing["timeline"]["audio"]), 1458 + 150)
        self.assertEqual(sum(p["duration_frames"] for p in timing["timeline"]["video"]), 1608)
        next_quote = self.service.requote(self.offer, self.revision(self.graph, timing))
        self.assertNotIn("audio:voice", [p["node_id"] for p in next_quote["remaining"]])
        self.assertEqual([next_quote[key] for key in (
            "retained_cents", "remaining_cents", "pending_unsent_review_cents",
            "projected_after_review_cents", "shortfall_after_review_cents")], [454, 432, 384, 502, 48])
        self.assertEqual(self.exposure(), 454)
        self.assertEqual(self.graph.completed_assets(self.run), before)
        info = documented_projection(self.graph, self.run)
        self.assertEqual((info["settled_cents"], info["unresolved_cents"]), (70, 384))
        self.assertTrue(info["requote_required"])
        with self.assertRaisesRegex(Conflict, "new quote"):
            self.graph.resume(self.run)
        self.assertEqual(calls, ["audio:voice"])

    def test_worker_matches_all_seven_requests_and_reserves_once(self):
        self.reserve()
        submitted = []

        def synthetic(context, destination):
            submitted.append(context.node.node_id)
            # Opaque dummy bytes for ledger/worker identity testing only.
            destination.write_bytes(b"synthetic-output")
            if context.node.kind == "audio":
                return {"sample_count": 640000, "sample_rate": 16000, "channels": 1, "sample_width": 2}
            return {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1, "frame_count": 240,
                    "duration_num": 8, "duration_den": 1}

        actions = {"audio": synthetic, "video": synthetic}
        worker = self.service.fixture_worker(self.offer, handlers=actions)
        for _ in range(7):
            self.assertTrue(worker.tick(self.run))
            self.assertEqual(self.exposure(), 454)
        self.assertEqual(submitted, ["audio:voice"] + [f"video:shot_{n}" for n in range(6)])
        self.assertTrue(all(r["state"] == "accepted" for r in self.service.ledger.inspect()))
        self.assertTrue(self.reserve()["replayed"])
        self.assertEqual(len(self.graph.completed_assets(self.run)), 7)
        # No future purchase needed: cancellation/expiry must not strand local work.
        self.graph.cancel(self.run)
        with patch("cutline.v3.costing.time.time", return_value=self.offer.created_at + 600):
            self.assertTrue(self.graph.get_run(self.run)["actions"]["resume"])
            self.graph.resume(self.run)
            self.assertTrue(worker.tick(self.run))
        self.assertEqual(len(submitted), 7)
        self.assertIn("quiet", self.graph.completed_assets(self.run))

    def test_reuse_requires_unchanged_ancestor_chain(self):
        data = example()
        data["shots"][1]["depends_on"].append("shot_0")
        data["shots"][2]["depends_on"].append("shot_1")
        rid = self.graph.create(self.revision(self.graph, data), request_id="chain")
        plan = self.service.preview(rid, run_cap_cents=454)
        self.reserve(offer=plan)

        def complete(context, destination):
            destination.write_bytes(b"synthetic-output")
            if context.node.kind == "audio":
                return {"sample_count": 640000, "sample_rate": 16000, "channels": 1, "sample_width": 2}
            return {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1, "frame_count": 240,
                    "duration_num": 8, "duration_den": 1}

        worker = self.service.fixture_worker(plan, handlers={"audio": complete, "video": complete})
        for _ in range(4):
            self.assertTrue(worker.tick(rid))
        saved = self.graph.completed_assets(rid)
        self.assertEqual(set(saved), {"voice", "shot_0", "shot_1", "shot_2"})
        data["shots"][0]["prompt"] += " Different opening."
        estimate = self.service.requote(plan, self.revision(self.graph, data))
        self.assertEqual(estimate["remaining_cents"], 384)
        self.assertEqual({p["node_id"] for p in estimate["remaining"]}, {f"video:shot_{i}" for i in range(6)})
        data["shots"][0]["prompt"] = example()["shots"][0]["prompt"]
        data["audio"][0]["text"] += " New words."
        estimate = self.service.requote(plan, self.revision(self.graph, data))
        self.assertEqual(estimate["remaining_cents"], 454)
        self.assertEqual(len(estimate["remaining"]), 7)
        self.assertEqual(self.graph.completed_assets(rid), saved)

    def test_accepted_then_requote_then_poll_stays_held_without_rebuy(self):
        self.reserve()
        calls = []

        def submit(context, destination):
            calls.append("submit")
            raise OperationAccepted("original_receipt")

        def poll(context, destination):
            state = self.graph.get_run(self.run)
            self.assertEqual(state["state"], "hold")
            self.assertFalse(state["actions"]["resume"])
            calls.append(context.claim.receipt)
            if len(calls) == 2:
                raise OperationPending()
            destination.write_bytes(b"synthetic")
            return {"sample_count": 640000, "sample_rate": 16000, "channels": 1, "sample_width": 2}

        worker = self.service.fixture_worker(self.offer, handlers={"audio": submit}, poll_handlers={"audio": poll})
        self.assertTrue(worker.tick(self.run))
        replacement = self.revision(self.graph, example(9))
        waiting = self.service.requote(self.offer, replacement)
        self.assertIsNone(waiting["remaining_cents"])
        self.assertEqual(waiting["awaiting_evidence"], ["audio:voice"])
        self.assertFalse(worker.tick(self.run))
        with patch("cutline.v3.store.time.time", return_value=time.time() + 2):
            self.assertTrue(worker.tick(self.run))
        self.assertEqual(calls, ["submit", "original_receipt", "original_receipt"])
        self.assertFalse(worker.tick(self.run))
        state = self.graph.get_run(self.run)
        self.assertEqual(state["state"], "hold")
        self.assertIn("new quote", state["public_error"])
        self.assertFalse(state["actions"]["resume"])
        with self.assertRaises(Conflict):
            self.graph.resume(self.run)
        self.assertEqual(self.service.requote(self.offer, replacement)["remaining_cents"], 432)
        self.assertEqual(self.exposure(), 454)
        self.assertEqual(self.service.ledger.inspect(self.speech.attempt)["state"], "accepted")

    def test_invoice_before_receipt_completion_is_never_delivery(self):
        for name, decisions in (("Charged", [("confirmed_charge", 70)]),
                                ("Free", [("confirmed_no_charge", 0)]),
                                ("Corrected", [("confirmed_charge", 70), ("correction", 42)])):
            with self.subTest(name=name):
                graph, service, rid = self.fresh(self.catalog.create(name))
                offer = service.preview(rid, run_cap_cents=454)
                self.reserve(service, offer)
                calls = []

                def submit(context, destination):
                    calls.append("submit")
                    raise OperationAccepted("saved_operation")

                def poll(context, destination):
                    calls.append(context.claim.receipt)
                    if len(calls) == 2:
                        raise OperationPending()
                    destination.write_bytes(b"synthetic")
                    return {"sample_count": 777600, "sample_rate": 16000, "channels": 1, "sample_width": 2}

                worker = service.fixture_worker(offer, handlers={"audio": submit}, poll_handlers={"audio": poll})
                self.assertTrue(worker.tick(rid))
                change = self.revision(graph, retimed())
                speech = offer.purchases[-1].attempt
                for version, (kind, cents) in enumerate(decisions):
                    service.ledger.reconcile(speech, kind=kind, amount_cents=cents, actor="qa",
                        evidence_id=f"invoice-{version}", evidence_ref=f"fixture:invoice-{version}",
                        reason="Synthetic invoice evidence", expected_version=version,
                        billing_at=int(time.time()) if cents else None)
                    estimate = service.requote(offer, change)
                    self.assertEqual(estimate["awaiting_evidence"], ["audio:voice"])
                    self.assertNotIn("audio:voice", [p["node_id"] for p in estimate["remaining"]])
                    self.assertIsNone(estimate["remaining_cents"])
                    self.assertIsNone(estimate["projected_after_review_cents"])
                self.assertFalse(worker.tick(rid))
                self.assertIsNone(service.requote(offer, change)["remaining_cents"])
                with patch("cutline.v3.store.time.time", return_value=time.time() + 2):
                    self.assertTrue(worker.tick(rid))
                result = service.requote(offer, change)
                self.assertEqual(result["remaining_cents"], 432)
                self.assertEqual(result["projected_after_review_cents"], 432 + decisions[-1][1])
                self.assertEqual(result["awaiting_evidence"], [])
                self.assertEqual(calls, ["submit", "saved_operation", "saved_operation"])
                self.assertFalse(graph.get_run(rid)["actions"]["resume"])

    def test_no_charge_receipt_can_finish_but_proven_unsent_requires_new_approval(self):
        self.reserve()
        calls = []

        def submit(context, destination):
            calls.append(context.node.node_id)
            raise OperationAccepted("receipt_free")

        def poll(context, destination):
            destination.write_bytes(b"synthetic")
            return {"sample_count": 640000, "sample_rate": 16000, "channels": 1, "sample_width": 2}

        worker = self.service.fixture_worker(self.offer, handlers={"audio": submit, "video": submit},
                                             poll_handlers={"audio": poll})
        self.assertTrue(worker.tick(self.run))
        self.service.ledger.reconcile(self.speech.attempt, kind="confirmed_no_charge", amount_cents=0,
            actor="qa", evidence_id="free", evidence_ref="fixture:free", reason="Free receipt", expected_version=0)
        self.assertTrue(worker.tick(self.run))
        self.assertTrue(worker.tick(self.run))
        self.assertEqual(calls, ["audio:voice", "video:shot_0"])
        _, service, rid = self.fresh(self.catalog.create("Unsent"))
        plan = service.preview(rid, run_cap_cents=454)
        self.reserve(service, plan)
        service.ledger.reconcile(plan.purchases[-1].attempt, kind="proven_not_dispatched", amount_cents=0,
            actor="qa", evidence_id="unsent", evidence_ref="fixture:unsent", reason="Proven unsent", expected_version=0)
        self.assertFalse(service.fixture_worker(plan, handlers={"audio": submit}).tick(rid))
        state = service.graph.get_run(rid)
        self.assertFalse(state["actions"]["resume"])
        self.assertIn("without a delivery receipt", state["public_error"])
        self.assertEqual(state["attempt_count"], 0)

    def test_fault_during_transport_is_held_and_not_bought_twice(self):
        self.reserve()
        calls = []

        def lost(context, destination):
            calls.append(context.claim.attempt_id)
            raise TimeoutError()

        worker = self.service.fixture_worker(self.offer, handlers={"audio": lost})
        self.assertTrue(worker.tick(self.run))
        self.assertEqual(self.service.ledger.inspect(self.speech.attempt)["state"], "uncertain")
        self.assertEqual(self.exposure(), 454)
        self.assertFalse(worker.tick(self.run))
        with self.assertRaises(Conflict):
            self.graph.resume(self.run)
        self.assertEqual(len(calls), 1)

    def test_exact_approval_no_partial_quote_or_different_pin(self):
        for stale in (replace(self.offer, purchases=self.offer.purchases[:-1]),
                      replace(self.offer, purchases=self.offer.purchases[::-1]),
                      replace(self.offer, run_id="old")):
            with self.assertRaises(Conflict):
                self.reserve(offer=stale)
        with self.assertRaises(Conflict):
            self.service.reserve(self.offer, approved_digest=digest("other"), approved_cents=454)
        with self.assertRaises(Conflict):
            self.service.reserve(self.offer, approved_digest=self.offer.fingerprint, approved_cents=453)
        with self.assertRaises(Conflict):
            PlanAdmission(self.graph, replace(PRICES, video_input=None))
        for changed in (replace(PRICES, credential_version="pin-2"),
                        replace(PRICES, provider_account="project-2"),
                        replace(PRICES, video_input=rate("prompt", "utf8-byte", 9000))):
            with self.assertRaises(Conflict):
                self.reserve(PlanAdmission(self.graph, changed))
        with patch("cutline.v3.plan_admission.time.time", return_value=self.offer.created_at + 600):
            with self.assertRaisesRegex(Conflict, "stale"):
                self.reserve()
        self.assertEqual(self.service.ledger.inspect(), [])

    def test_rollback_midway_including_events(self):
        original = self.service.ledger._insert_reservation
        calls = []

        def insert(*args):
            original(*args)
            calls.append(1)
            if len(calls) == 4:
                raise RuntimeError("interrupted")

        with patch.object(self.service.ledger, "_insert_reservation", side_effect=insert):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.reserve()
        self.assertEqual(self.service.ledger.inspect(), [])
        with self.graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_events").fetchone()[0], 0)
        self.assertFalse(self.reserve()["replayed"])

    def test_race_last_balance_in_sibling_workspaces(self):
        other, sibling, rid = self.fresh(self.catalog.create("Sibling"))
        second = sibling.preview(rid, run_cap_cents=454)
        with self.assertRaises(Conflict):
            self.reserve(sibling, replace(self.offer, run_id=rid))
        self.graph.legacy.reserve_topic_suggestion(DAILY_CAP - 454)
        start = Barrier(2)

        def compete(pair):
            start.wait(timeout=5)
            try:
                return self.reserve(*pair)["replayed"]
            except Conflict as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, [(self.service, self.offer), (sibling, second)]))
        self.assertEqual(results.count(False), 1)
        self.assertIn("UTC day spending limit is short by 454 cents", next(r for r in results if r))
        self.assertEqual(sorted(len(s.ledger.inspect()) for s in (self.service, sibling)), [0, 7])

    def test_changed_identity_and_concurrent_worker_dispatch(self):
        self.reserve()
        changed = replace(PRICES, credential_version="pin-2")
        new = PlanAdmission(self.graph, changed, read_schedule=lambda: changed)
        changed_offer = new.preview(self.run, run_cap_cents=454)
        self.assertEqual([p.attempt for p in self.offer.purchases], [p.attempt for p in changed_offer.purchases])
        with self.assertRaises(Conflict):
            self.reserve(new, changed_offer)
        with self.assertRaises(Conflict):
            self.service.ledger.mark_dispatching(self.speech.attempt)
        with self.assertRaises(Conflict):
            self.service.ledger.reserve(self.speech.quote, attempt_id="independent", approved_cents=70,
                run_cap_cents=454, credential_version="synthetic-pin-1", provider_model="fixture-speech")
        claim = self.claim()
        with self.assertRaises(Conflict):
            self.graph.record_fixture_dispatch(claim)
        with self.assertRaises(Conflict):
            self.service.begin_fixture(self.offer, replace(claim, token="not-current"))
        barrier = Barrier(2)

        def contend(_):
            barrier.wait(timeout=5)
            return self.service.begin_fixture(self.offer, claim)

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(contend, range(2))), [True, False])
        self.service.ledger.record_outcome(self.speech.attempt, state="uncertain")
        self.assertFalse(self.service.begin_fixture(self.offer, claim))
        self.assertTrue(self.reserve()["replayed"])
        self.assertEqual(self.exposure(), 454)
        self.assertEqual([a["action"] for a in self.service.ledger.inspect(self.speech.attempt)["audit"]],
                         ["reserve", "dispatch", "uncertain"])

    def test_missing_or_stale_grant_and_cancel_history(self):
        self.reserve()
        self.graph.cancel(self.run)
        state = self.graph.get_run(self.run)
        self.assertEqual(state["state"], "cancelled")
        self.assertFalse(state["actions"]["resume"])
        self.assertIn("unsent reservations", state["public_error"])
        with self.assertRaisesRegex(Conflict, "cancelled"):
            self.graph.resume(self.run)
        self.assertIsNone(self.claim())
        self.assertTrue(self.reserve()["replayed"])
        self.assertEqual(self.exposure(), 454)
        self.assertEqual(self.service.ledger.inspect(self.speech.attempt)["state"], "prepared")

    def tariff_boundary(self):
        # Synthetic times, not a claim about the timezone of an invoice.
        now = self.offer.created_at
        prices = replace(PRICES, valid_from=now, valid_until=now + 1)
        self.service = PlanAdmission(self.graph, prices, read_schedule=lambda: prices)
        with patch("time.time", return_value=now):
            self.offer = self.service.preview(self.run, run_cap_cents=454)
        self.speech = self.offer.purchases[-1]
        return now + 1

    def test_tariff_window_and_same_amount_still_require_new_consent(self):
        for fields in ({"valid_until": None}, {"valid_from": False}, {"valid_from": 5, "valid_until": 5}):
            with self.assertRaises(ValueError):
                replace(PRICES, **fields)
        cutoff = self.tariff_boundary()
        self.assertEqual({p.quote.expires_at for p in self.offer.purchases}, {cutoff})
        for now in (cutoff - 2, cutoff):
            with patch("time.time", return_value=now):
                with self.assertRaisesRegex(Conflict, "tariff"):
                    self.service.preview(self.run, run_cap_cents=454)
                with self.assertRaisesRegex(Conflict, "stale"):
                    self.reserve()
        prices = renewed_prices(valid_from=cutoff)
        current = PlanAdmission(self.graph, prices, read_schedule=lambda: prices)
        with patch("time.time", return_value=cutoff):
            offer = current.preview(self.run, run_cap_cents=454)
            self.assertEqual(offer.maximum_cents, self.offer.maximum_cents)
            self.assertEqual(offer.purchases[0].quote.expires_at, cutoff + 600)
            with self.assertRaisesRegex(Conflict, "Approval"):
                current.reserve(offer, approved_digest=self.offer.fingerprint, approved_cents=454)
            self.assertEqual(self.exposure(), 0)
            self.assertFalse(self.reserve(current, offer)["replayed"])
            self.assertEqual(self.exposure(), 454)

    def test_tariff_expires_after_claim_no_intent_or_new_reservation(self):
        cutoff = self.tariff_boundary()
        with patch("time.time", return_value=cutoff - 1):
            self.reserve()
            claim = self.claim()
        with patch("time.time", return_value=cutoff):
            with self.assertRaisesRegex(Conflict, "expired"):
                self.service.begin_fixture(self.offer, claim)
            self.assertTrue(self.reserve()["replayed"])
        prices = self.service.schedule
        reopened = PlanAdmission(V3Store(self.graph.legacy, self.graph.scope), prices, read_schedule=lambda: prices)
        with patch("time.time", return_value=cutoff - 1):
            self.assertEqual(reopened.saved_offer(self.run), self.offer)
            with self.assertRaisesRegex(Conflict, "reconcile"):
                reopened.begin_fixture(self.offer, claim)
            with self.assertRaisesRegex(Conflict, "new quote"):
                reopened.graph.resume(self.run)
            self.assertEqual(self.exposure(), 454)
            self.assertEqual(reopened.ledger.inspect(self.speech.attempt)["state"], "prepared")

    def test_tariff_replaced_mid_ttl_blocks_captured_worker_before_intent(self):
        prices = PRICES
        service = PlanAdmission(self.graph, PRICES, read_schedule=lambda: prices)
        calls = []
        with patch("time.time", return_value=self.offer.created_at + 1):
            for prices in (None, renewed_prices()):
                with self.assertRaisesRegex(Conflict, "tariff"):
                    self.reserve(service)
                self.assertEqual(self.exposure(), 0)
            prices = PRICES
            self.reserve(service)
            worker = service.fixture_worker(self.offer, handlers={"audio": lambda *_: calls.append(1)})
            prices = renewed_prices()
            self.assertTrue(worker.tick(self.run))
            self.assertEqual(calls, [])
            hold = service.ledger.inspect(self.speech.attempt)
            self.assertEqual((hold["state"], self.exposure()), ("prepared", 454))
            self.assertEqual([e["action"] for e in hold["audit"]], ["reserve"])

    def test_tariff_or_budget_temporarily_unavailable_does_not_consume_consent(self):
        prices = PRICES
        service = PlanAdmission(self.graph, prices, read_schedule=lambda: prices)
        self.reserve(service)
        claim = self.claim()
        before = service.ledger.inspect()
        prices = None
        with self.assertRaisesRegex(Conflict, "tariff"):
            service.begin_fixture(self.offer, claim)
        prices = PRICES
        with patch.object(service.ledger.store, "check_account_budget", side_effect=Conflict("headroom")):
            with self.assertRaisesRegex(Conflict, "headroom"):
                service.begin_fixture(self.offer, claim)
        self.assertEqual(service.ledger.inspect(), before)
        self.assertEqual(self.exposure(), 454)
        with self.graph.tx(False) as cx:
            self.assertFalse(self.graph._requires_requote(cx, self.run))
        self.assertTrue(service.begin_fixture(self.offer, claim))
        self.assertFalse(service.begin_fixture(self.offer, claim))
        self.assertEqual(self.exposure(), 454)
        audit = service.ledger.inspect(self.speech.attempt)["audit"]
        self.assertEqual([e["action"] for e in audit], ["reserve", "dispatch"])

    def test_tariff_changed_inside_intent_rolls_back_markers_and_latches_hold(self):
        prices = PRICES
        service = PlanAdmission(self.graph, prices, read_schedule=lambda: prices)
        self.reserve(service)
        claim = self.claim()
        record = self.graph._record_fixture_dispatch

        def rotate(*args):
            nonlocal prices
            record(*args)
            prices = renewed_prices()

        with patch.object(self.graph, "_record_fixture_dispatch", side_effect=rotate):
            with self.assertRaisesRegex(Conflict, "tariff"):
                service.begin_fixture(self.offer, claim)
        with self.graph.tx(False) as cx:
            events = [r[0] for r in cx.execute("SELECT kind FROM v3_events WHERE run_id=?", (self.run,))]
        self.assertNotIn("fixture_dispatch", events)
        self.assertEqual(events.count("plan_requote"), 1)
        self.assertEqual(service.ledger.inspect(self.speech.attempt)["state"], "prepared")
        prices = PRICES
        with self.assertRaisesRegex(Conflict, "reconcile"):
            service.begin_fixture(self.offer, claim)

    def test_tariff_replaced_post_commit_zero_callbacks_vs_one_lost_ack(self):
        for rotate in (True, False):
            prices = PRICES
            graph, _, rid = self.fresh(self.catalog.create("Rotated" if rotate else "Timeout"))
            service = PlanAdmission(graph, PRICES, read_schedule=lambda: prices)
            offer = service.preview(rid, run_cap_cents=454)
            self.reserve(service, offer)
            calls = []
            begin = service.begin_fixture

            def after_intent(*args):
                nonlocal prices
                granted = begin(*args)
                if rotate:
                    prices = renewed_prices()
                return granted

            def lost_ack(*args):
                calls.append("sent")
                raise TimeoutError()

            with patch.object(service, "begin_fixture", side_effect=after_intent):
                worker = service.fixture_worker(offer, handlers={"audio": lost_ack})
                self.assertTrue(worker.tick(rid))
            reopened = PlanAdmission(V3Store(graph.legacy, graph.scope), PRICES)
            self.assertTrue(self.reserve(reopened, reopened.saved_offer(rid))["replayed"])
            self.assertFalse(reopened.fixture_worker(offer, handlers={"audio": lost_ack}).tick(rid))
            self.assertEqual(calls, [] if rotate else ["sent"])
            self.assertEqual(reopened.ledger.inspect(offer.purchases[-1].attempt)["state"], "uncertain")
            self.assertEqual(sum(r["ceiling"] for r in reopened.ledger.inspect()), 454)

    def test_tariff_expires_during_commit_no_callback_and_hold_survives_restart(self):
        cutoff = self.tariff_boundary()
        begin = self.service.begin_fixture
        calls = []
        with patch("time.time", return_value=cutoff - 1) as clock:
            self.reserve()

            def pause_after_intent(*args):
                granted = begin(*args)
                clock.return_value = cutoff
                return granted

            handlers = {"audio": lambda ctx, dest: calls.append(ctx.claim.attempt_id)}
            with patch.object(self.service, "begin_fixture", side_effect=pause_after_intent):
                self.assertTrue(self.service.fixture_worker(self.offer, handlers=handlers).tick(self.run))
            self.assertEqual(clock.return_value, cutoff)
            reopened = PlanAdmission(V3Store(self.graph.legacy, self.graph.scope), self.service.schedule)
            original = reopened.saved_offer(self.run)
            self.assertTrue(self.reserve(reopened, original)["replayed"])
            self.assertFalse(reopened.fixture_worker(original, handlers=handlers).tick(self.run))
            self.assertEqual(calls, [])
            held = reopened.ledger.inspect(self.speech.attempt)
            self.assertEqual((held["state"], held["ceiling"]), ("uncertain", 70))
            self.assertEqual(self.exposure(), 454)
            prices = replace(PRICES, valid_from=cutoff)
            replacement = PlanAdmission(self.graph, prices, read_schedule=lambda: prices)
            with self.assertRaisesRegex(Conflict, "bound"):
                self.reserve(replacement, replacement.preview(self.run, run_cap_cents=454))
            self.assertEqual(self.exposure(), 454)

    def test_tariff_rollover_does_not_erase_an_accepted_receipt(self):
        cutoff = self.tariff_boundary()
        calls = []

        def submit(ctx, destination):
            calls.append("submit")
            raise OperationAccepted("saved_before_cutoff")

        def poll(ctx, destination):
            calls.append(ctx.claim.receipt)
            raise OperationPending()

        with patch("time.time", return_value=cutoff - 1):
            self.reserve()
            worker = self.service.fixture_worker(self.offer, handlers={"audio": submit})
            self.assertTrue(worker.tick(self.run))
        with patch("time.time", return_value=cutoff + 2):
            reopened = PlanAdmission(V3Store(self.graph.legacy, self.graph.scope), self.service.schedule)
            worker = reopened.fixture_worker(reopened.saved_offer(self.run), handlers={"audio": submit},
                                             poll_handlers={"audio": poll})
            self.assertFalse(worker.tick(self.run))
            self.assertEqual(calls, ["submit", "saved_before_cutoff"])
            self.assertEqual(self.exposure(), 454)

    def test_expired_unstarted_plan_explains_reconciliation_without_futile_claim(self):
        self.reserve()
        worker = self.service.fixture_worker(self.offer, handlers={})
        with patch("cutline.v3.costing.time.time", return_value=self.offer.created_at + 600):
            for _ in range(2):
                self.assertFalse(worker.tick(self.run))
                state = self.graph.get_run(self.run)
                self.assertEqual((state["state"], state["attempt_count"]), ("hold", 0))
                self.assertFalse(state["actions"]["resume"])
                self.assertIn("expired", state["public_error"])
                with self.assertRaisesRegex(Conflict, "expired"):
                    self.graph.resume(self.run)
        with patch("time.time", return_value=self.offer.created_at + 1):
            reopened = V3Store(self.graph.legacy, self.graph.scope)
            with self.assertRaisesRegex(Conflict, "expired"):
                reopened.resume(self.run)
            self.assertFalse(worker.tick(self.run))
            self.assertEqual(reopened.get_run(self.run)["attempt_count"], 0)
        self.assertEqual(self.exposure(), 454)

    def test_after_expiry_replay_is_read_only(self):
        self.reserve()
        claim = self.claim()
        with patch("cutline.v3.costing.time.time", return_value=self.offer.created_at + 600):
            self.assertTrue(self.reserve()["replayed"])
            with self.assertRaisesRegex(Conflict, "expired"):
                self.service.begin_fixture(self.offer, claim)
        self.assertEqual(self.service.ledger.inspect(self.speech.attempt)["state"], "prepared")
        self.assertEqual(self.exposure(), 454)

    def test_modified_queue_refused_before_reservation(self):
        with self.graph.tx() as cx:
            cx.execute("UPDATE v3_nodes SET request_digest=? WHERE node_id='video:shot_0'",
                       (digest("different"),))
        with self.assertRaisesRegex(Conflict, "materialized"):
            self.reserve()
        self.assertEqual(self.exposure(), 0)

    def test_invalid_edit_keeps_original_frozen(self):
        self.reserve()
        with self.assertRaisesRegex(Conflict, "minimum"):
            self.service.requote(self.offer, self.revision(self.graph, example(minimum=None)))
        self.assertIsNone(self.claim())
        self.assertEqual(self.exposure(), 454)

    def test_discrepant_invoice_surfaces_and_stops_subsequent_account_spending(self):
        self.reserve()
        _, sibling, rid = self.fresh(self.catalog.create("New"))
        self.assertTrue(self.service.begin_fixture(self.offer, self.claim()))
        self.service.ledger.record_outcome(self.speech.attempt, state="accepted", receipt_ref="fixture:one")
        self.settle(self.speech, 71)
        self.assertEqual(self.exposure(), 455)
        with self.assertRaisesRegex(Conflict, "discrepancy"):
            self.reserve(sibling, sibling.preview(rid, run_cap_cents=454))
        self.assertEqual(sibling.ledger.inspect(), [])

    def test_exposure_property_for_every_partial_completion_prefix(self):
        self.reserve()
        maximum = self.offer.maximum_cents
        for index, p in enumerate(self.offer.purchases):
            # Simulate audited independent evidence, not a new dispatch.
            self.settle(p, 1 + index * 10)
            rows = self.service.ledger.inspect()
            self.assertLessEqual(sum(r["ceiling"] for r in rows if r["disposition"] == "exposure")
                                 + sum(r["ceiling"] for r in rows if r["disposition"] == "reserved"),
                                 maximum)
            self.assertTrue(self.reserve()["replayed"])
            self.assertEqual(len(self.service.ledger.inspect()), 7)


class PriceTests(unittest.TestCase):
    def test_documented_standard_fixture_components_do_not_create_live_authorization(self):
        path = Path(__file__).resolve().parents[1] / "docs/v3/provider-capabilities-2026-12-09.json"
        pricing = json.loads(path.read_text())["pricing"]
        self.assertEqual(pricing["invoice_minimum"], "unknown")
        self.assertEqual(pricing["invoice_rounding"], "unknown")
        from decimal import Decimal
        def price(value):
            return int(Decimal(value) * 1_000_000)

        for kind, row, keys in (("text", 0, ("input", "output_including_thinking")),
                                ("speech", 2, ("text_input", "audio_output")),
                                ("video", 4, ("text_image_video_input", "video_output"))):
            amounts = [price(pricing["rates"][row][key]) for key in keys]
            self.assertEqual([t.amount(1_000_000) for t in DOCUMENTED[kind]], amounts)
        self.assertEqual(DOCUMENTED["video_text"].amount(1_000_000), price(pricing["rates"][4]["text_output"]))
        self.assertEqual(DOCUMENTED["video"][1].amount(5792), 69_504)
        with self.assertRaises(Conflict):
            replace(PRICES, speech_output=DOCUMENTED["speech"][1])

    def test_per_request_minima_reference_inputs_and_critic(self):
        exact = Units.exact
        output = rate("seconds", "second", 20_000, minimum_units=4, increment=2)
        token = rate("tokens", "token", 5, minimum_units=3, increment=2)

        def clip(seconds):
            charges = request_charges("video", (token, output), exact(1), exact(seconds),
                                       conditioning=(token, exact(5)), text_output=(token, exact(7)))
            return [x.tariff.amount(x.maximum_quantity) for x in charges]
        self.assertEqual(clip(3), [20, 80_000, 30, 40])
        self.assertGreater(2 * sum(clip(3)), sum(clip(6)))
        for kind, lane in (("text", "planning"), ("speech", "narration"),
                           ("reference", "references"), ("critic", "quality_review")):
            charges = request_charges(kind, (token, token), exact(9), Units(1, 3, None))
            self.assertEqual([c.category for c in charges], [lane, lane])
            self.assertIsNone(charges[-1].maximum_quantity)

    def test_authenticated_wsgi_read_only_projection(self):
        h = routes.V3Routes()
        self.addCleanup(h.doCleanups)
        h.setUp()
        run_id = h.admit(h.plan())[2]["id"]
        url = "/api/v3/runs/" + run_id + "/cost-projection"
        status, _, info = h.call(url)
        self.assertEqual(status, 200, info)
        self.assertEqual(info["lower_bound_microusd"], 24 * 69_504)
        self.assertIsNone(info["minimum_frames"])
        self.assertIsNone(info["estimated_microusd"])
        self.assertIsNone(info["maximum_microusd"])
        self.assertFalse(info["provider_dispatch_authorized"])
        self.assertNotIn("prompt", json.dumps(info))
        self.assertEqual(h.call("/api/v3/spending")[2]["attempts"], [])
        self.assertEqual(h.call(url, headers={"HTTP_AUTHORIZATION": ""})[0], 401)
        self.assertNotEqual(h.call(url, scope="missing")[0], 200)
        self.assertEqual(h.call(url, data={})[0], 404)


class OfflineComparisonTests(unittest.TestCase):
    """Authenticated previews consumed by the real offline admission endpoint."""

    def setUp(self):
        self.h = routes.V3Routes()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        guard = patch("socket.socket", side_effect=AssertionError("Comparison is offline."))
        guard.start()
        self.addCleanup(guard.stop)
        self.small = self.h.plan(manifest=example(8, None))
        larger = retimed()
        larger["duration_policy"].update(minimum_frames=None, target_frames=1350)
        self.large = self.h.plan(manifest=larger)

    def compare(self, entries, cap=550, *, mode="offline", extra=None, **options):
        body = {"api_version": routes.API_VERSION, "mode": mode, "comparison_cents": cap,
                "ranked_plans": [{"plan_id": p["plan_id"], "rank": r} for p, r in entries],
                **(extra or {})}
        status, _, value = self.h.call("/api/v3/plans/compare", data=body, **options)
        return status, value

    def records(self):
        with self.h.root.tx(False) as cx:
            return {name: [tuple(r) for r in cx.execute("SELECT * FROM " + name + " ORDER BY rowid")]
                    for name in ("v3_runs", "v3_api_plans", "v3_events", "v3_nodes", "v3_attempts",
                                 "v3_spend_reservations", "v3_spend_events")}

    def test_ranked_affordable_edits_without_filling_or_authorizing(self):
        before = self.records()
        for large_rank, small_rank, ceiling, expected in (
                (1, 2, 550, self.large), (1, 2, 500, self.small), (1, 1, 800, self.small),
                (2, 1, 800, self.small), (1, 2, 454, self.small), (1, 2, 453, None)):
            status, result = self.compare([(self.large, large_rank), (self.small, small_rank)], ceiling)
            self.assertEqual(status, 200, result)
            self.assertIsNone(result["minimum_frames"])
            self.assertEqual(result["pricing"], "synthetic_fixture_only")
            self.assertFalse(result["is_paid_quote"])
            self.assertFalse(result["provider_dispatch_authorized"])
            self.assertEqual([(v["duration_frames"], v["fixture_maximum_cents"]) for v in result["comparisons"]],
                             [(1608, 502), (1350, 454)])
            self.assertEqual(result["selected_plan_id"], expected and expected["plan_id"])
            self.assertNotIn("plan_digest", json.dumps(result))
        self.assertEqual(result["comparisons"][1]["ceiling_gap_cents"], 1)
        self.assertIn("cancel", result["choices"])
        self.assertEqual(self.records(), before)

    def test_comparison_snapshots_account_limit_but_never_reserves(self):
        self.h.root.reserve_topic_suggestion(DAILY_CAP - 454)
        before = self.records()
        status, result = self.compare([(self.large, 1), (self.small, 2)])
        self.assertEqual(status, 200, result)
        self.assertEqual(result["selected_plan_id"], self.small["plan_id"])
        self.assertEqual(result["comparisons"][0]["account_gap_cents"], 48)
        self.assertEqual(result["comparisons"][0]["account_window"], "UTC day")
        self.assertEqual(self.records(), before)

    def test_fixed_minimum_and_editorial_intent_are_not_substitutable(self):
        exact = self.h.plan(manifest=example(9))
        status, report = self.compare([(exact, 1)], 454)
        self.assertEqual(status, 200, report)
        self.assertEqual(report["minimum_frames"], 1350)
        self.assertIsNone(report["selected_plan_id"])
        self.assertEqual(report["comparisons"][0]["ceiling_gap_cents"], 48)
        self.assertIn("explicitly_revise", report["choices"])
        other = example(8, None)
        other["audio"][0]["text"] = "A different narrator script must not replace this story."
        changed = self.h.plan(manifest=other)
        before = self.records()
        for entries in ([(exact, 1), (self.small, 2)], [(self.small, 2), (exact, 1)],
                        [(self.small, 1), (changed, 2)]):
            status, report = self.compare(entries)
            self.assertEqual((status, report["code"]), (409, "COMPARISON_HELD"))
            self.assertNotIn("selected_plan_id", report)
        self.assertEqual(self.records(), before)

    def test_unknown_scope_stale_or_incomplete_previews_hold_the_entire_set(self):
        unsupported = example(8, None)
        unsupported["shots"][-1]["depends_on"] = []
        unpriced = self.h.plan(manifest=unsupported)
        entries = [(self.small, 1)]
        before = self.records()
        self.assertEqual(self.compare(entries, headers={"HTTP_AUTHORIZATION": ""})[0], 401)
        self.assertEqual(self.compare(entries, scope="missing")[0], 409)
        self.assertEqual(self.compare(entries, mode="live")[0], 409)
        self.assertEqual(self.compare(entries, extra={"tariff": "mine"})[0], 400)
        self.assertEqual(self.compare(entries, cap=True)[0], 400)
        self.assertEqual(self.compare([(self.small, True)])[0], 400)
        self.assertEqual(self.compare(entries * 2)[0], 400)
        self.assertEqual(self.compare([({"plan_id": "plan_" + "1" * 32}, 1)])[0], 404)
        self.assertEqual(self.compare(entries + [(unpriced, 2)])[0], 409)
        with patch("cutline.v3.plan_admission.COMPARISON_FIXTURE", None):
            self.assertEqual(self.compare(entries)[0], 409)
        other = self.h.studio.workspaces.create("Another comparison workspace")
        cookie = self.h.studio.workspaces.cookie(other).split(";", 1)[0]
        self.assertEqual(self.compare(entries, scope=other, cookie=cookie)[0], 404)
        with patch("cutline.v3.api.time.time", return_value=self.small["expires_at"]):
            self.assertEqual(self.compare(entries)[0], 409)
        self.assertEqual(self.records(), before)

    def test_explicit_admission_uses_selected_revision_then_comparison_refuses_replacement(self):
        entries = [(self.large, 1), (self.small, 2)]
        selected = self.compare(entries, 480)[1]["selected_plan_id"]
        self.assertEqual(selected, self.small["plan_id"])
        status, _, admitted = self.h.admit({"plan_id": selected}, request_id="chosen-preview")
        self.assertEqual(status, 201, admitted)
        before = self.records()
        self.assertEqual(self.h.call("/api/v3/runs/" + admitted["id"])[2]["revision_id"], self.small["revision_id"])
        status, result = self.compare(entries, 900)
        self.assertEqual((status, result["code"]), (409, "COMPARISON_HELD"))
        self.assertNotIn("selected_plan_id", result)
        replay = self.h.admit({"plan_id": selected}, request_id="chosen-preview")[2]
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["id"], admitted["id"])
        self.assertEqual(self.records(), before)

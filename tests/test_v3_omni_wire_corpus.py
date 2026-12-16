"""Versioned, authored wire examples run through the actual no-network adapters."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from cutline.db import Conflict
from cutline.v3.assets import AssetStore
from cutline.v3.costing import BudgetLedger
from cutline.v3.execution import TrustedScope
from cutline.v3.motion_capabilities import REVISION, snapshot
from cutline.v3.plan_admission import COMPARISON_FIXTURE
from cutline.v3.provider_adapters import (
    API_REVISION, INTERACTIONS, MODEL, AdapterError, PollPolicy, PreparedRequest,
    ProviderJournal, TransportResponse, normalize_file, normalize_interaction,
    prepare_omni_request, pricing_inputs,
)
from cutline.v3.store import V3Store

import test_v3_provider_adapters as adapters
import test_v3_worker_provider_receipts as workers


CORPUS = json.loads((Path(__file__).parent / "fixtures/v3_omni_wire/2026-12-16.1.json").read_bytes())
REQUEST, CASES = CORPUS["request"], CORPUS["cases"]
RECEIPT, FILE = "job-original", adapters.URI


def reply(name):
    wire = CASES[name]["transport"]
    if wire["body"] is None:
        return TimeoutError("Synthetic lost response")
    return TransportResponse(wire["status"], wire["body"].encode("utf-8"), tuple(wire["headers"].items()))


def synthetic_clip(path, seconds):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                    f"color=c=blue:s=720x1280:r=24:d={seconds}", "-c:v", "libx264", "-threads", "2",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart", str(path)],
                   check=True, capture_output=True, timeout=40)
    return path.read_bytes()


def active_file(media):
    active = json.loads(reply("file_active").body)
    active.update(sizeBytes=str(len(media)), sha256Hash=base64.b64encode(hashlib.sha256(media).digest()).decode())
    return TransportResponse(200, json.dumps(active).encode())


class WireContractCorpusTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("Wire corpus must not use a socket.")))

    def lane(self):
        harness = adapters.AdapterJournalTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        return harness

    def retained(self, lane, *, state):
        row = lane.ledger.inspect(lane.request.identity.attempt_id)
        self.assertEqual((row["state"], row["disposition"], row["authorized_cents"], row["ceiling"]),
                         (state, "reserved", 10, 10))
        self.assertIsNone(row["billing_at"])
        self.assertEqual(row["version"], 0)
        self.assertEqual(lane.journal.request(lane.request.identity.attempt_id).digest, lane.request.digest)

    def test_public_synthetic_inventory_and_original_request_pin_match_profile(self):
        self.assertEqual((CORPUS["schema"], CORPUS["revision"]), ("cutline.omni-wire-fixtures.v1", "2026-12-16.1"))
        self.assertEqual(CORPUS["approved_live_captures"], [])
        profile = CORPUS["profile"]
        self.assertEqual((profile["model"], profile["endpoint"], profile["api_revision"], profile["capability_revision"]),
                         (MODEL, INTERACTIONS, API_REVISION, REVISION))
        self.assertEqual((profile["live_account"], profile["creative_quality"], profile["all_in_price"]),
                         ("unverified", "inconclusive", None))
        rules = snapshot()["modes"][profile["enabled_mode"]]
        self.assertTrue(rules["offline_adapter"])
        self.assertFalse(rules["dispatch_authorized"])
        durations = list(range(rules["minimum_seconds"], rules["maximum_seconds"] + 1, rules["duration_step_seconds"]))
        self.assertEqual(REQUEST["documented_durations_seconds"], durations)
        for _, case in CASES.items():
            self.assertIn(case["source"], CORPUS["source_registry"])
            self.assertIn(case["provenance"], ("documentation_shape", "synthetic_fault"))
            self.assertEqual(case["redaction"], "public_synthetic_no_credentials")
        self.assertTrue(all(source in CORPUS["source_registry"] for source in REQUEST["source"]))
        self.assertEqual(REQUEST["redaction"], "public_synthetic_no_credentials")
        self.assertNotRegex(json.dumps(CORPUS), r"AIza[A-Za-z0-9_-]{20,}|X-Goog-Signature|access_token|Authorization")

        request = prepare_omni_request(REQUEST["spec"], identity=adapters.identity())
        self.assertEqual(request.body, REQUEST["body"])
        self.assertEqual(PreparedRequest.from_dict(request.to_dict()), request)
        self.assertIsNone(pricing_inputs(request)["maximum_microusd"])
        self.assertFalse(pricing_inputs(request)["authorizes_dispatch"])
        for duration in durations:
            prepared = prepare_omni_request({**REQUEST["spec"], "duration_seconds": duration}, identity=adapters.identity())
            self.assertEqual(prepared.body["response_format"]["duration"], f"{duration}s")
        for change, code in REQUEST["rejected_changes"]:
            with self.subTest(change=change), self.assertRaises(AdapterError) as caught:
                prepare_omni_request({**REQUEST["spec"], **change}, identity=adapters.identity())
            self.assertEqual(caught.exception.code, code)
        stale = {**request.to_dict(), "motion_contract_revision": "expired-fixture-contract"}
        with self.assertRaises(AdapterError) as caught:
            PreparedRequest.from_dict(stale)
        self.assertEqual(caught.exception.code, "UNSUPPORTED_PIN")

    def test_documented_shape_normalizes_wire_and_redacts_synthetic_refusal_message(self):
        request = prepare_omni_request(REQUEST["spec"], identity=adapters.identity())
        for name, case in CASES.items():
            if case["expected_normalized"] is None:
                continue
            with self.subTest(name=name):
                raw = reply(name).body
                if case["phase"] == "file":
                    self.assertEqual(normalize_file(raw, locator=FILE)["state"], case["expected_normalized"])
                    continue
                normalized = normalize_interaction(raw, request=request, expected_receipt=RECEIPT)
                self.assertEqual((normalized.receipt, normalized.status, normalized.response_digest),
                                 (RECEIPT, case["expected_normalized"], hashlib.sha256(raw).hexdigest()))
                self.assertEqual(json.loads(normalized.evidence_json)["financial_outcome"], "unknown")
                self.assertNotIn("Fixture-only policy fault", normalized.evidence_json)

    def test_create_failures_reopen_without_another_post_or_releasing_exposure(self):
        for name, case in CASES.items():
            if case["phase"] != "submit" or case["expected_error"] is None:
                continue
            with self.subTest(name=name):
                lane = self.lane()
                aid = lane.request.identity.attempt_id
                adapter = lane.adapter(reply(name))
                result = adapter.submit(aid)
                self.assertEqual((result["phase"], result["error_code"], result["has_receipt"]),
                                 (case["expected_adapter_state"], case["expected_error"], False))
                self.assertEqual([call.method for call in lane.transport.calls], ["POST"])
                self.assertEqual(json.loads(lane.transport.calls[0].body_json), REQUEST["body"])
                self.assertEqual(lane.transport.calls[0].credential_version, lane.request.identity.credential_version)
                lane.journal = ProviderJournal(lane.store, lane.ledger)
                self.assertEqual(lane.adapter().submit(aid)["dispatch_count"], 1)
                self.assertEqual(lane.transport.calls, [])
                self.retained(lane, state="uncertain")

    def test_read_faults_keep_the_original_receipt_and_hold_the_quoted_amount(self):
        for name, case in CASES.items():
            if case["phase"] == "submit" or (case["expected_error"] is None and name != "refusal_fault"):
                continue
            with self.subTest(name=name):
                lane = self.lane()
                aid = lane.request.identity.attempt_id
                policy = PollPolicy(max_media_bytes=48) if name == "oversized_download" else PollPolicy()
                if case["phase"] == "poll":
                    adapter = lane.adapter(reply("accepted"), reply(name), policy=policy)
                else:
                    responses = [reply("completed_uri")]
                    if case["phase"] == "download":
                        responses.append(reply("file_active"))
                    adapter = lane.adapter(*responses, reply(name), policy=policy)
                self.assertTrue(adapter.submit(aid)["has_receipt"])
                lane.tick()
                result = adapter.poll(aid) if case["phase"] == "poll" else adapter.download(aid)
                self.assertEqual((result["phase"], result["error_code"]),
                                 (case["expected_adapter_state"], case["expected_error"]))
                self.assertEqual(lane.journal._row(aid)["receipt"], RECEIPT)
                self.assertIsNone(result["asset_revision_id"])
                self.assertEqual(result["dispatch_count"], 1)
                before = list(lane.transport.calls)
                adapter.submit(aid)
                self.assertEqual(lane.transport.calls, before)
                self.retained(lane, state="accepted")

    def test_older_observation_and_delayed_duplicate_success_reuse_the_original_asset(self):
        lane = self.lane()
        aid = lane.request.identity.attempt_id
        media = synthetic_clip(lane.root / "sequence.mp4", 3)
        adapter = lane.adapter(reply("accepted"), reply("completed_uri"),
                               reply("older_processing_after_success"), reply("delayed_duplicate_success"),
                               active_file(media), TransportResponse(200, media, (("Content-Type", "video/mp4"),)))
        self.assertTrue(adapter.submit(aid)["has_receipt"])
        lane.tick()
        first = adapter.poll(aid)
        accepted = lane.journal._row(aid)
        self.assertEqual((first["phase"], first["provider_status"]), ("completed", "completed"))
        for name in ("older_processing_after_success", "delayed_duplicate_success"):
            lane.tick()
            current = adapter.poll(aid)
            with self.subTest(name=name):
                self.assertEqual((current["phase"], current["provider_status"]),
                                 (CASES[name]["expected_adapter_state"], "completed"))
                persisted = lane.journal._row(aid)
                self.assertEqual((persisted["receipt"], persisted["updated_ms"], persisted["initial_locator"]),
                                 (RECEIPT, accepted["updated_ms"], FILE))
                self.assertEqual(persisted["observation_json"], accepted["observation_json"])
        with lane.store.tx(False) as cx:
            stale = [json.loads(row[0]) for row in cx.execute(
                "SELECT evidence_json FROM v3_provider_events WHERE attempt_id=? AND kind='stale_response'", (aid,))]
        self.assertEqual(stale, [{"response_digest": hashlib.sha256(reply("older_processing_after_success").body).hexdigest()}])
        self.assertEqual(hashlib.sha256(reply("delayed_duplicate_success").body).hexdigest(),
                         json.loads(accepted["observation_json"])["raw_response_digest"])
        delivered = adapter.download(aid)
        aid_revision = delivered["asset_revision_id"]
        self.assertIsNotNone(aid_revision)
        self.assertEqual([(call.method, call.url) for call in lane.transport.calls], [
            ("POST", INTERACTIONS), ("GET", INTERACTIONS + "/" + RECEIPT),
            ("GET", INTERACTIONS + "/" + RECEIPT), ("GET", INTERACTIONS + "/" + RECEIPT),
            ("GET", FILE), ("GET", FILE + ":download?alt=media")])
        lane.journal = ProviderJournal(lane.store, lane.ledger)
        replay = lane.adapter(credential_version=None)
        self.assertEqual(replay.submit(aid)["dispatch_count"], 1)
        self.assertEqual(replay.download(aid)["asset_revision_id"], aid_revision)
        self.assertEqual(lane.transport.calls, [])
        asset = AssetStore(lane.store).get(aid_revision)
        self.assertEqual(asset.sha256, hashlib.sha256(media).hexdigest())
        self.assertEqual(asset.metadata["provider_request_digest"], lane.request.digest)
        AssetStore(lane.store).path(asset, verify=True)
        with lane.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_assets WHERE kind='video'").fetchone()[0], 1)
        self.retained(lane, state="accepted")

    def test_documented_cancel_shape_cannot_release_or_repeat_the_fixture_call(self):
        lane = self.lane()
        aid = lane.request.identity.attempt_id
        adapter = lane.adapter(reply("accepted"), reply("cancelled"))
        self.assertTrue(adapter.submit(aid)["has_receipt"])
        cancelled = adapter.cancel(aid)
        self.assertEqual((cancelled["phase"], cancelled["provider_status"]), ("cancelled", "cancelled"))
        self.assertEqual(adapter.cancel(aid)["dispatch_count"], 1)
        self.assertEqual([(c.method, c.url) for c in lane.transport.calls], [
            ("POST", INTERACTIONS), ("POST", INTERACTIONS + "/" + RECEIPT + "/cancel")])
        self.assertEqual(lane.journal._row(aid)["receipt"], RECEIPT)
        self.retained(lane, state="accepted")

    def test_receipt_and_request_are_not_accessible_in_a_different_workspace(self):
        lane = self.lane()
        aid = lane.request.identity.attempt_id
        lane.adapter(reply("accepted")).submit(aid)
        workspace = lane.catalog.create("Fixture sibling")
        sibling = lane.catalog.store(workspace)
        scope = TrustedScope("owner", workspace)
        journal = ProviderJournal(V3Store(sibling, scope), BudgetLedger(sibling, "owner/" + workspace))
        for reader in (journal.request, journal.public):
            with self.subTest(reader=reader.__name__), self.assertRaisesRegex(Conflict, "unavailable"):
                reader(aid)
        self.assertEqual(lane.journal._row(aid)["receipt"], RECEIPT)
        self.retained(lane, state="accepted")


class WorkerWireCorpusTests(unittest.TestCase):
    def test_versioned_submit_and_delivery_request_survive_worker_reopen_without_extra_posts(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("Worker wire fixture must not open a socket.")))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "fixture.mp4"
            raw = synthetic_clip(media, 15)
            graph, service = workers.reopen(root / "state")
            rid = graph.create(workers.revision_for_receipt_fixture(graph), request_id="versioned-wire-fixture")
            offer = service.preview(rid, run_cap_cents=500)
            service.reserve(offer, approved_digest=offer.fingerprint, approved_cents=offer.maximum_cents)
            aid = offer.purchases[0].attempt
            transport = adapters.FixtureTransport(
                reply("accepted"), reply("processing"), reply("completed_uri"), reply("file_processing"),
                active_file(raw), TransportResponse(200, raw, (("Content-Type", "video/mp4"),)))
            now = time.time()
            for offset in (0, 10, 20, 30, 40, 50):
                graph, service = workers.reopen(root / "state")
                fixture = service.worker(rid, transport=transport,
                    credential_version=COMPARISON_FIXTURE.credential_version, clock=lambda: now + offset)
                with patch("cutline.v3.store.time.time", return_value=now + offset):
                    workers.workspace(graph, fixture).tick()
                timeline = next(node for node in graph.get_run(rid)["nodes"] if node["kind"] == "timeline")
                if timeline["state"] == "done":
                    break
            self.assertEqual(timeline["state"], "done")
            self.assertEqual(transport.responses, [])
            self.assertEqual([(c.method, c.url) for c in transport.calls], [
                ("POST", INTERACTIONS), ("GET", INTERACTIONS + "/" + RECEIPT),
                ("GET", INTERACTIONS + "/" + RECEIPT), ("GET", FILE), ("GET", FILE),
                ("GET", FILE + ":download?alt=media")])
            self.assertTrue(all(not c.allow_redirects for c in transport.calls))
            self.assertEqual({c.credential_version for c in transport.calls}, {COMPARISON_FIXTURE.credential_version})
            request = fixture.journal.request(aid)
            self.assertEqual(request.digest, offer.purchases[0].quote.request_digest)
            self.assertEqual(json.loads(transport.calls[0].body_json), request.body)
            status = fixture.journal.public(aid)
            self.assertEqual((status["dispatch_count"], status["poll_count"], status["file_poll_count"], status["download_count"]),
                             (1, 2, 2, 1))
            self.assertEqual((status["transport"], status["creative_quality"], status["production_qualified"]),
                             ("offline_fixture", "inconclusive", False))
            self.assertEqual(fixture.journal._row(aid)["receipt"], RECEIPT)
            asset = AssetStore(graph).get(status["asset_revision_id"])
            self.assertEqual((asset.sha256, asset.metadata["fps_num"], asset.metadata["frame_count"], asset.provenance),
                             (hashlib.sha256(raw).hexdigest(), 24, 360, "synthetic_offline"))
            self.assertEqual(asset.metadata["provider_request_digest"], request.digest)
            self.assertEqual(asset.metadata["creative_quality"], "inconclusive")
            AssetStore(graph).path(asset, verify=True)
            held = service.ledger.inspect(aid)
            self.assertEqual((held["state"], held["disposition"], held["ceiling"], held["billing_at"]),
                             ("accepted", "reserved", offer.maximum_cents, None))

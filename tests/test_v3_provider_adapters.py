"""Offline transport fixtures exercise real journal/ledger and decoded MP4s.

The requests never leave this process. Success proves these contracts, not
provider access, real-world generation quality, or an authorization to spend.
"""
from dataclasses import replace
import base64
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.workspaces import Workspaces
from cutline.v3.assets import AssetStore
from cutline.v3.costing import BudgetLedger, CATEGORIES, Charge, Quote, Tariff
from cutline.v3.execution import TrustedScope
from cutline.v3.provider_adapters import (
    API_REVISION, INTERACTIONS, MODEL, AdapterError, OmniAdapter, PollPolicy,
    PreparedRequest, ProviderIdentity, ProviderJournal, TransportResponse,
    capability_report, file_uri, normalize_file, normalize_interaction,
    prepare_omni_request, pricing_inputs,
)
from cutline.v3.store import V3Store


SPEC = {"mode": "text_to_video", "prompt": "A bird lands on a branch.",
        "duration_seconds": 3, "width": 720, "height": 1280}
URI = "https://generativelanguage.googleapis.com/v1beta/files/fixture-video"


def identity(**changes):
    values = dict(scope=TrustedScope("owner", "default"), run_id="run-1",
                  execution_revision_id="revision-1", node_id="video-1",
                  attempt_id="attempt-1", credential_version="pin-original",
                  provider_account_id="project-original")
    values.update(changes)
    return ProviderIdentity(**values)


def prepared(**changes):
    return prepare_omni_request({**SPEC, **changes}, identity=identity())


def document(status="in_progress", *, receipt="job-original", video=None, **changes):
    value = {"id": receipt, "status": status, "model": MODEL, "steps": []}
    if video is not None:
        value["steps"] = [{"type": "model_output", "content": [{"type": "video", "mime_type": "video/mp4", **video}]}]
    value.update(changes)
    return value


def response(value, status=200, **kwargs):
    return TransportResponse(status, json.dumps(value).encode(), **kwargs)


class FixtureTransport:
    offline_fixture = True

    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def request(self, request):
        self.calls.append(request)
        if not self.responses:
            raise AssertionError("Unexpected offline transport call")
        value = self.responses.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value


class Crash(BaseException):
    pass


class RequestContractTests(unittest.TestCase):
    def test_request_roundtrip_pins_every_identity_and_uses_raw_rest_shape(self):
        request = prepared()
        self.assertEqual(request, PreparedRequest.from_dict(request.to_dict()))
        self.assertEqual(request.body["response_format"]["duration"], "3s")
        self.assertEqual(request.content()["headers"]["Api-Revision"], API_REVISION)
        for name, value in (("attempt_id", "another-attempt"), ("credential_version", "another-pin"),
                            ("provider_account_id", "another-project"), ("node_id", "another-node"),
                            ("execution_revision_id", "another-revision")):
            changed = prepare_omni_request(SPEC, identity=identity(**{name: value}))
            self.assertNotEqual(request.digest, changed.digest)
        tampered = request.to_dict()
        tampered["body"]["input"] = "Another purchased request"
        with self.assertRaises(AdapterError):
            PreparedRequest.from_dict(tampered)

    def test_unsupported_requests_are_rejected_before_any_transport(self):
        cases = ({"mode": "extend"}, {"duration_seconds": True}, {"duration_seconds": 2},
                 {"duration_seconds": 16}, {"width": 360}, {"prompt": ""},
                 {"prompt": "text\x00"}, {"prompt": "x" * 8193}, {"seed": 1})
        for change in cases:
            with self.subTest(change=change), self.assertRaises(AdapterError):
                prepared(**change)
        with self.assertRaises(AdapterError):
            identity(model="arbitrary-model")
        self.assertFalse(capability_report()["production_qualified"])
        self.assertFalse(pricing_inputs(prepared())["complete"])
        self.assertIsNone(pricing_inputs(prepared())["maximum_microusd"])

    def test_untrusted_uris_never_become_download_destinations(self):
        self.assertEqual(file_uri("files/fixture-video"), URI)
        self.assertEqual(file_uri(URI + ":download?alt=media"), URI)
        self.assertEqual(file_uri(URI + ":download"), URI)
        for value in ("http://generativelanguage.googleapis.com/v1beta/files/a", "https://evil.invalid/a",
                      URI + "?key=secret", URI + "#fragment", URI + "/../private",
                      URI + ":download?alt=media&key=secret", URI + ":download?alt=json",
                      "files/../private", "https://generativelanguage.googleapis.com@evil.invalid/v1beta/files/a"):
            with self.subTest(value=value), self.assertRaises(AdapterError):
                file_uri(value)

    def test_wire_shape_rejects_sdk_shortcuts_unknown_fields_and_bad_usage(self):
        good = document("completed", video={"uri": URI})
        self.assertEqual(normalize_interaction(json.dumps(good).encode(), request=prepared()).locator, URI)
        invalid = [document("completed", output_video={"uri": URI}),
                   document("invented_status"), document(receipt="bad/receipt"),
                   document(model="different-model"), document(usage={"total_tokens": True}),
                   document(usage={"unknown": 12}), document("completed", video={"uri": URI, "mime_type": "image/png"}),
                   document("completed", video={"data": "invalid!"})]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(AdapterError):
                normalize_interaction(json.dumps(value).encode(), request=prepared())

    def test_bounded_strict_json_rejects_duplicates_nonfinite_depth_and_surrogates(self):
        raw_cases = (b'{"id":"a","id":"b"}', b'{"x":NaN}', b'{"x":1e999}',
                     b'{"x":"\\ud800"}', b'{"x":' + b'['*26 + b'0' + b']'*26 + b'}')
        for raw in raw_cases:
            with self.subTest(raw=raw[:80]), self.assertRaises(AdapterError):
                normalize_interaction(raw, request=prepared())
        with self.assertRaises(AdapterError):
            normalize_interaction(b" "*300, request=prepared(), policy=PollPolicy(max_json_bytes=200))

    def test_file_readiness_and_identity_are_independent(self):
        info = {"name": "files/fixture-video", "state": "PROCESSING"}
        self.assertEqual(normalize_file(json.dumps(info).encode(), locator=URI)["state"], "PROCESSING")
        for changes in ({"state": "ACTIVE"}, {"state": "invented"}, {"name": "files/other"},
                        {"downloadUri": "https://evil.invalid/file"}, {"sizeBytes": "999999999999"}):
            with self.subTest(changes=changes), self.assertRaises(AdapterError):
                normalize_file(json.dumps({**info, **changes}).encode(), locator=URI)


class AdapterJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.legacy = Store(self.root / "account")
        self.catalog = Workspaces(self.legacy)
        self.store = V3Store(self.legacy, identity().scope)
        self.ledger = BudgetLedger(self.legacy, "owner/default")
        self.request = prepared()
        now = int(time.time())
        self.quote = Quote("owner/default", "run-1", "revision-1", self.request.digest,
            "offline-fixture-tariff", (Charge("create", "video",
              Tariff("fixture", "v1", "operation", 100000, evidence_ref="fixture:explicitly-not-real-price"), 1, 1, 1),),
            tuple((kind, "No external operation occurs in this offline fixture") for kind in sorted(CATEGORIES - {"video"})),
            now, now+600)
        self.ledger.reserve(self.quote, attempt_id="attempt-1", approved_cents=10, run_cap_cents=100,
                            credential_version="pin-original", provider_model=MODEL)
        self.journal = ProviderJournal(self.store, self.ledger)
        self.journal.prepare(self.request)
        self.now = float(now)

    def adapter(self, *responses, **kwargs):
        self.transport = FixtureTransport(*responses)
        return OmniAdapter(self.journal, transport=self.transport, credential_version=kwargs.pop("credential_version", "pin-original"),
            provider_account_id=kwargs.pop("provider_account_id", "project-original"), clock=lambda: self.now, **kwargs)

    def tick(self, seconds=60):
        self.now += seconds

    def assert_retained(self):
        state = self.ledger.inspect("attempt-1")
        self.assertEqual(state["ceiling"], 10)
        self.assertEqual(state["disposition"], "reserved")

    def test_live_transport_is_impossible_without_explicit_fixture(self):
        with self.assertRaisesRegex(AdapterError, "offline fixture"):
            OmniAdapter(self.journal, transport=object(), credential_version="pin-original", provider_account_id="project-original")

    def test_pins_and_scoped_reservation_are_required_before_io(self):
        for kwargs in ({"credential_version": None}, {"credential_version": "changed-key"},
                       {"provider_account_id": "other-project"}):
            adapter = self.adapter(**kwargs)
            self.assertEqual(adapter.submit("attempt-1")["dispatch_count"], 0)
            self.assertEqual(self.transport.calls, [])
            self.assert_retained()
        altered = prepare_omni_request(SPEC, identity=identity(node_id="other-node"))
        with self.assertRaises(Conflict):
            self.journal.prepare(altered)
        child = self.catalog.store(self.catalog.create("Other workspace"))
        other = V3Store(child, TrustedScope("owner", child.root.name))
        other_journal = ProviderJournal(other, BudgetLedger(child, "owner/"+child.root.name))
        with self.assertRaises(Conflict):
            other_journal.request("attempt-1")

    def test_one_create_and_immutable_receipt_even_after_restart(self):
        adapter = self.adapter(response(document()))
        first = adapter.submit("attempt-1")
        self.assertEqual(first["phase"], "accepted")
        self.assertEqual(first["dispatch_count"], 1)
        self.assertEqual(adapter.submit("attempt-1")["dispatch_count"], 1)
        self.assertEqual(len(self.transport.calls), 1)
        call = self.transport.calls[0]
        self.assertEqual((call.method, call.url, call.credential_version), ("POST", INTERACTIONS, "pin-original"))
        self.assertFalse(call.allow_redirects)
        restarted = self.adapter()
        self.assertTrue(restarted.submit("attempt-1")["has_receipt"])
        self.assertEqual(self.transport.calls, [])
        self.assert_retained()
        with self.assertRaises(sqlite3.IntegrityError), self.store.tx() as cx:
            cx.execute("UPDATE v3_provider_attempts SET receipt='new' WHERE attempt_id='attempt-1'")

    def test_lost_ack_and_crash_after_intent_never_resubmit(self):
        adapter = self.adapter(TimeoutError("secret provider URL"))
        first = adapter.submit("attempt-1")
        self.assertEqual(first["phase"], "uncertain")
        self.assertNotIn("secret", json.dumps(first))
        self.assertEqual(adapter.poll("attempt-1")["error_code"], "RECEIPT_REQUIRED")
        adapter.submit("attempt-1")
        self.assertEqual(len(self.transport.calls), 1)
        self.assert_retained()

    def test_crash_between_shared_ledger_intent_and_transport_never_posts(self):
        self.assertTrue(self.ledger.mark_dispatching("attempt-1"))
        adapter = self.adapter()
        state = adapter.submit("attempt-1")
        self.assertEqual(state["error_code"], "DISPATCH_UNCERTAIN")
        adapter.submit("attempt-1")
        self.assertEqual(self.transport.calls, [])
        self.assert_retained()

    def test_crash_after_dispatch_before_ack_keeps_create_count_one(self):
        adapter = self.adapter(Crash())
        with self.assertRaises(Crash):
            adapter.submit("attempt-1")
        self.assertEqual(self.journal.public("attempt-1")["phase"], "dispatching")
        restarted = self.adapter()
        self.assertEqual(restarted.submit("attempt-1")["phase"], "uncertain")
        self.assertEqual(self.transport.calls, [])
        self.assert_retained()

    def test_receipt_and_uri_survive_strict_response_failure(self):
        adapter = self.adapter(response(document("completed", video={"uri": URI}, unexpected="new contract")))
        result = adapter.submit("attempt-1")
        self.assertTrue(result["has_receipt"])
        self.assertEqual(result["error_code"], "UNKNOWN_RESPONSE_FIELD")
        self.assertEqual(self.journal._row("attempt-1")["initial_locator"], URI)
        self.assertEqual(self.ledger.inspect("attempt-1")["state"], "accepted")
        adapter.submit("attempt-1")
        self.assertEqual(len(self.transport.calls), 1)

    def test_received_receipt_is_recovered_after_crash_before_ledger_ack(self):
        adapter = self.adapter(response(document()))
        with patch.object(self.ledger, "record_outcome", side_effect=Crash()):
            with self.assertRaises(Crash):
                adapter.submit("attempt-1")
        self.assertTrue(self.journal.public("attempt-1")["has_receipt"])
        self.tick()
        restarted = self.adapter(response(document()))
        self.assertEqual(restarted.poll("attempt-1")["financial"]["state"], "accepted")
        self.assertEqual([c.method for c in self.transport.calls], ["GET"])
        self.assert_retained()

    def test_http_rejection_never_releases_or_automatically_retries(self):
        adapter = self.adapter(response({"error": "private detail"}, status=402))
        state = adapter.submit("attempt-1")
        self.assertEqual(state["phase"], "rejected")
        self.assertEqual(state["error_code"], "BILLING_REJECTED")
        adapter.submit("attempt-1")
        self.assertEqual(len(self.transport.calls), 1)
        self.assert_retained()

    def test_poll_backoff_limit_and_deadline_are_durable(self):
        adapter = self.adapter(response(document()), response(document()), policy=PollPolicy(max_polls=1))
        adapter.submit("attempt-1")
        adapter.poll("attempt-1")
        self.assertEqual(len(self.transport.calls), 1)
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["poll_count"], 1)
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["error_code"], "READ_LIMIT_REACHED")
        self.assertEqual(len(self.transport.calls), 2)
        self.tick(600)
        self.assertEqual(adapter.poll("attempt-1")["error_code"], "OPERATION_DEADLINE")
        self.assert_retained()

    def test_rate_limit_retry_after_is_bounded_without_new_create(self):
        adapter = self.adapter(response(document()), response({}, 429, headers=(("Retry-After", "99999999"),)), response(document()))
        adapter.submit("attempt-1")
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["error_code"], "HTTP_RATE_LIMIT")
        self.tick(59)
        adapter.poll("attempt-1")
        self.assertEqual(len(self.transport.calls), 2)
        self.tick(1)
        self.assertEqual(adapter.poll("attempt-1")["phase"], "accepted")
        self.assertEqual([c.method for c in self.transport.calls], ["POST", "GET", "GET"])

    def test_original_receipt_and_model_cannot_be_replaced_during_poll(self):
        adapter = self.adapter(response(document()), response(document(receipt="other-job")), response(document(model="other-model")))
        adapter.submit("attempt-1")
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["error_code"], "RECEIPT_MISMATCH")
        self.assertEqual(self.journal._row("attempt-1")["receipt"], "job-original")
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["error_code"], "MODEL_PIN_MISMATCH")
        self.assert_retained()

    def test_unsupported_continuation_and_failed_async_are_not_new_purchase_intents(self):
        adapter = self.adapter(response(document("requires_continuation")), response(document("failed", errors=[{"code": "RESOURCE_EXHAUSTED", "message": "sensitive details"}])))
        self.assertEqual(adapter.submit("attempt-1")["error_code"], "UNSUPPORTED_CONTINUATION")
        self.tick()
        state = adapter.poll("attempt-1")
        self.assertEqual(state["phase"], "failed")
        self.assertNotIn("sensitive", json.dumps(state))
        adapter.submit("attempt-1")
        adapter.poll("attempt-1")
        self.assertEqual(len(self.transport.calls), 2)
        self.assert_retained()

    def test_cancel_is_one_intent_and_keeps_financial_uncertainty(self):
        adapter = self.adapter(response(document()), TimeoutError("lost cancellation ack"), response(document("cancelled")))
        adapter.submit("attempt-1")
        self.assertTrue(adapter.cancel("attempt-1")["cancel_requested"])
        adapter.cancel("attempt-1")
        self.assertEqual(len(self.transport.calls), 2)
        self.assertTrue(self.transport.calls[1].url.endswith("/job-original/cancel"))
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["phase"], "cancelled")
        self.assert_retained()

    def test_cancel_before_submit_makes_no_provider_call(self):
        adapter = self.adapter()
        self.assertEqual(adapter.cancel("attempt-1")["phase"], "cancelled")
        adapter.submit("attempt-1")
        self.assertEqual(self.transport.calls, [])
        self.assert_retained()

    def test_completed_file_processing_is_not_download_ready(self):
        adapter = self.adapter(response(document("completed", video={"uri": URI})),
                               response({"name": "files/fixture-video", "state": "PROCESSING"}))
        adapter.submit("attempt-1")
        state = adapter.download("attempt-1")
        self.assertEqual(state["provider_status"], "completed")
        self.assertIsNone(state["asset_revision_id"])
        self.assertEqual(state["download_count"], 0)
        self.assert_retained()

    def test_expired_file_retains_original_receipt_and_never_repurchases(self):
        adapter = self.adapter(response(document("completed", video={"uri": URI})), response({}, 410))
        adapter.submit("attempt-1")
        self.assertEqual(adapter.download("attempt-1")["error_code"], "FILE_EXPIRED")
        self.assertTrue(self.journal.public("attempt-1")["has_receipt"])
        adapter.submit("attempt-1")
        self.assertEqual(len(self.transport.calls), 2)
        self.assert_retained()

    def test_file_read_budget_survives_restart(self):
        adapter = self.adapter(response(document("completed", video={"uri": URI})),
            response({"name": "files/fixture-video", "state": "PROCESSING"}), policy=PollPolicy(max_file_polls=1))
        adapter.submit("attempt-1")
        adapter.download("attempt-1")
        self.tick()
        restarted = self.adapter(policy=PollPolicy(max_file_polls=1))
        self.assertEqual(restarted.download("attempt-1")["error_code"], "READ_LIMIT_REACHED")
        self.assertEqual(self.transport.calls, [])
        self.assert_retained()

    def test_oversized_creation_response_retains_dispatch_uncertainty(self):
        adapter = self.adapter(TransportResponse(200, b"x" * 201), policy=PollPolicy(max_json_bytes=200))
        self.assertEqual(adapter.submit("attempt-1")["error_code"], "RESPONSE_TOO_LARGE")
        adapter.submit("attempt-1")
        self.assertEqual(len(self.transport.calls), 1)
        self.assert_retained()

    def test_valid_later_observation_cannot_clear_identity_conflict(self):
        adapter = self.adapter(response(document("completed", video={"uri": URI})),
            response(document("completed", video={"uri": "files/other-video"})),
            response(document("completed", video={"uri": URI})))
        adapter.submit("attempt-1")
        self.tick()
        self.assertTrue(adapter.poll("attempt-1")["contract_review_required"])
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["error_code"], "CONTRACT_REVIEW_REQUIRED")
        self.assertEqual(adapter.download("attempt-1")["error_code"], "CONTRACT_REVIEW_REQUIRED")
        self.assertEqual(len(self.transport.calls), 3)

    def test_changed_uri_is_held_and_original_locator_retained(self):
        adapter = self.adapter(response(document("completed", video={"uri": URI})),
                               response(document("completed", video={"uri": "files/other-video"})))
        adapter.submit("attempt-1")
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["error_code"], "MEDIA_IDENTITY_CHANGED")
        self.assertEqual(self.journal._row("attempt-1")["latest_locator"], URI)
        self.assertEqual(adapter.download("attempt-1")["error_code"], "CONTRACT_REVIEW_REQUIRED")
        self.assertEqual(adapter.download("attempt-1")["error_code"], "CONTRACT_REVIEW_REQUIRED")
        self.assertEqual(len(self.transport.calls), 2)

    def test_terminal_conflict_and_stale_observation_preserve_original_state(self):
        adapter = self.adapter(response(document("completed", video={"uri": URI}, updated="2026-12-09T01:00:00Z")),
            response(document(updated="2026-12-09T00:00:00Z")), response(document("failed")))
        adapter.submit("attempt-1")
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["provider_status"], "completed")
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["error_code"], "TERMINAL_STATE_CONFLICT")
        self.assert_retained()

    def test_redirects_oversize_and_malformed_headers_fail_without_exposing_details(self):
        adapter = self.adapter(response(document(), final_url="https://evil.invalid/"))
        self.assertEqual(adapter.submit("attempt-1")["error_code"], "UNSAFE_REDIRECT")
        self.assert_retained()


class AdapterMediaTests(unittest.TestCase):
    setUp = AdapterJournalTests.setUp
    adapter = AdapterJournalTests.adapter
    tick = AdapterJournalTests.tick
    assert_retained = AdapterJournalTests.assert_retained

    @classmethod
    def setUpClass(cls):
        cls.media_temp = tempfile.TemporaryDirectory()
        path = Path(cls.media_temp.name) / "fixture.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
            "testsrc2=size=720x1280:rate=24:duration=3", "-c:v", "libx264", "-preset", "ultrafast",
            "-crf", "32", "-threads", "2", "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart", str(path)],
            check=True, timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        cls.media = path.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.media_temp.cleanup()

    def test_inline_media_is_decoded_persisted_and_reused_without_io(self):
        adapter = self.adapter(response(document("completed", video={"data": base64.b64encode(self.media).decode()})))
        adapter.submit("attempt-1")
        result = adapter.download("attempt-1")
        self.assertEqual(result["phase"], "downloaded")
        asset = AssetStore(self.store).get(result["asset_revision_id"])
        self.assertEqual(asset.sha256, hashlib.sha256(self.media).hexdigest())
        self.assertEqual((asset.metadata["frame_count"], asset.metadata["fps_num"]), (72, 24))
        self.assertEqual(asset.provenance, "synthetic_offline")
        self.assertEqual(asset.metadata["creative_quality"], "inconclusive")
        restarted = self.adapter()
        self.assertEqual(restarted.download("attempt-1")["asset_revision_id"], asset.revision_id)
        self.assertEqual(self.transport.calls, [])
        self.assert_retained()

    def test_already_received_bytes_and_saved_asset_need_no_original_credential(self):
        adapter = self.adapter(response(document("completed", video={"data": base64.b64encode(self.media).decode()})))
        adapter.submit("attempt-1")
        adapter.credential_version = None
        result = adapter.download("attempt-1")
        self.assertEqual(result["phase"], "downloaded")
        self.assertEqual(len(self.transport.calls), 1)
        restarted = self.adapter(credential_version=None, provider_account_id="now-different-project")
        replay = restarted.download("attempt-1")
        self.assertEqual(replay["asset_revision_id"], result["asset_revision_id"])
        self.assertEqual(self.transport.calls, [])
        self.assert_retained()

    def test_inline_cache_evicts_prior_attempt_but_recovers_without_new_create(self):
        raw = base64.b64encode(self.media).decode()
        second = prepare_omni_request(SPEC, identity=identity(attempt_id="attempt-2", node_id="video-2"))
        second_quote = replace(self.quote, request_digest=second.digest)
        self.ledger.reserve(second_quote, attempt_id="attempt-2", approved_cents=10, run_cap_cents=100,
                            credential_version="pin-original", provider_model=MODEL)
        self.journal.prepare(second)
        adapter = self.adapter(response(document("completed", video={"data": raw})),
            response(document("completed", receipt="job-second", video={"data": raw})),
            response(document("completed", video={"data": raw})))
        adapter.submit("attempt-1")
        adapter.submit("attempt-2")
        self.assertLessEqual(sum(len(x.media_bytes or b"") for x in adapter._results.values()), len(self.media))
        self.tick()
        self.assertEqual(adapter.download("attempt-1")["phase"], "downloaded")
        self.assertEqual([x.method for x in self.transport.calls], ["POST", "POST", "GET"])
        self.assertTrue(self.transport.calls[-1].url.endswith("/job-original"))
        self.assert_retained()

    def test_file_active_download_verifies_hash_and_size(self):
        adapter = self.adapter(response(document("completed", video={"uri": URI})),
          response({"name": "files/fixture-video", "state": "ACTIVE", "mimeType": "video/mp4",
                    "sizeBytes": str(len(self.media)), "sha256Hash": base64.b64encode(hashlib.sha256(self.media).digest()).decode()}),
          TransportResponse(200, self.media, (("Content-Type", "video/mp4"),)))
        adapter.submit("attempt-1")
        self.assertEqual(adapter.download("attempt-1")["phase"], "downloaded")
        self.assertEqual([x.method for x in self.transport.calls], ["POST", "GET", "GET"])
        self.assertEqual(self.transport.calls[-1].url, URI+":download?alt=media")
        self.assert_retained()

    def test_downloaded_bytes_must_match_authoritative_file_hash(self):
        adapter = self.adapter(response(document("completed", video={"uri": URI})),
            response({"name": "files/fixture-video", "state": "ACTIVE", "mimeType": "video/mp4",
                      "sizeBytes": str(len(self.media)), "sha256Hash": "0" * 64}), TransportResponse(200, self.media))
        adapter.submit("attempt-1")
        result = adapter.download("attempt-1")
        self.assertEqual(result["error_code"], "MEDIA_HASH_MISMATCH")
        self.assertIsNone(result["asset_revision_id"])
        adapter.submit("attempt-1")
        self.assertEqual(len(self.transport.calls), 3)
        self.assert_retained()

    def test_saved_media_corruption_is_held_and_not_replaced(self):
        adapter = self.adapter(response(document("completed", video={"data": base64.b64encode(self.media).decode()})))
        adapter.submit("attempt-1")
        result = adapter.download("attempt-1")
        assets = AssetStore(self.store)
        asset = assets.get(result["asset_revision_id"])
        path = assets.path(asset)
        path.write_bytes(b"broken")
        restarted = self.adapter()
        state = restarted.download("attempt-1")
        self.assertEqual(state["phase"], "hold")
        self.assertEqual(state["asset_revision_id"], asset.revision_id)
        self.assertEqual(self.transport.calls, [])
        self.assert_retained()

    def test_crash_after_asset_commit_recovers_same_revision_without_download(self):
        adapter = self.adapter(response(document("completed", video={"data": base64.b64encode(self.media).decode()})))
        adapter.submit("attempt-1")
        with patch.object(self.journal, "complete_asset", side_effect=Crash()):
            with self.assertRaises(Crash):
                adapter.download("attempt-1")
        with self.store.tx(False) as cx:
            original = cx.execute("SELECT revision_id FROM v3_assets").fetchone()[0]
        restarted = self.adapter(credential_version=None)
        self.assertEqual(restarted.download("attempt-1")["asset_revision_id"], original)
        self.assertEqual(self.transport.calls, [])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_assets").fetchone()[0], 1)

    def test_corrupt_download_is_held_without_repurchase(self):
        adapter = self.adapter(response(document("completed", video={"data": base64.b64encode(b"not mp4"*12).decode()})))
        adapter.submit("attempt-1")
        state = adapter.download("attempt-1")
        self.assertEqual(state["error_code"], "VIDEO_CONTAINER")
        self.assertIsNone(state["asset_revision_id"])
        adapter.submit("attempt-1")
        self.assertEqual(len(self.transport.calls), 1)
        self.assert_retained()

    def test_unrelated_asset_cannot_be_completed_using_copied_request_metadata(self):
        adapter = self.adapter(response(document("completed", video={"data": base64.b64encode(self.media).decode()})))
        adapter.submit("attempt-1")
        state = adapter.download("attempt-1")
        owned = AssetStore(self.store)
        good = owned.get(state["asset_revision_id"])
        wrong = owned.ingest(owned.path(good), asset_id="unrelated", kind="video", metadata=good.metadata,
                             provenance="owned_import", producer_node_id="unrelated")
        with self.assertRaisesRegex(AdapterError, "provider contract"):
            self.journal.complete_asset("attempt-1", wrong.revision_id)

    def test_media_digest_remains_pinned_when_intermediate_poll_has_only_uri(self):
        raw = base64.b64encode(self.media).decode()
        alternate = base64.b64encode(self.media + b"different").decode()
        adapter = self.adapter(response(document("completed", video={"uri": URI, "data": raw})),
            response(document("completed", video={"uri": URI})),
            response(document("completed", video={"uri": URI, "data": alternate})))
        adapter.submit("attempt-1")
        self.tick()
        adapter.poll("attempt-1")
        self.tick()
        self.assertEqual(adapter.poll("attempt-1")["error_code"], "MEDIA_IDENTITY_CHANGED")
        self.assertEqual(adapter.download("attempt-1")["error_code"], "CONTRACT_REVIEW_REQUIRED")
        # A repeat must not erase the conflict and reuse the earlier cached bytes.
        self.assertEqual(adapter.download("attempt-1")["error_code"], "CONTRACT_REVIEW_REQUIRED")
        self.assertIsNone(self.journal.public("attempt-1")["asset_revision_id"])


if __name__ == "__main__":
    unittest.main()

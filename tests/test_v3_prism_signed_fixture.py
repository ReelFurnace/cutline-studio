"""Offline comparison only: synthetic thought markers and usage, no database or HTTP."""
from contextlib import redirect_stderr, redirect_stdout
import copy
from hashlib import sha256
import io
import json
import unittest
from unittest.mock import patch

from cutline.v3.execution import canonical
from tools import v3_prism_projection as prism
from tools import v3_prism_signed_fixture as signed
from test_v3_prism_projection import synthetic


MARKER = "offline-marker.NOT-a-receipt+/="


def envelope(text):
    data = synthetic(text)
    data["steps"].insert(0, {"type": "thought", "signature": MARKER})
    return data


def wire(data):
    return canonical(data).encode()


class SignedFixtureTests(unittest.TestCase):
    def setUp(self):
        for target in ("socket.socket", "sqlite3.connect"):
            denied = self.enterContext(patch(target, side_effect=AssertionError("No network or database")))
            self.addCleanup(denied.assert_not_called)
        self.control = prism.prism()[1]
        self.text = canonical(self.control)
        self.reply = envelope(self.text)
        self.packet = json.loads((prism.FIXTURES / "prism-claims-v1.json").read_bytes())
        self.pin = json.loads((prism.FIXTURES / (prism.PROFILE + ".json")).read_bytes())

    def reject(self, raw):
        stream = io.StringIO()
        with (patch.object(prism, "evaluate") as evaluate, self.assertNoLogs(level="DEBUG"),
              redirect_stdout(stream), redirect_stderr(stream), self.assertRaises(ValueError) as caught):
            signed.assess_signed_fixture(raw)
        evaluate.assert_not_called()
        self.assertNotIn(MARKER, str(caught.exception))
        self.assertEqual(stream.getvalue(), "")

    def test_two_reviewed_prefixes_only_final_text_reaches_original_director(self):
        stream = io.StringIO()
        for extra in ({}, {"summary": []}):
            self.reply["steps"][0].update(extra)
            raw = wire(self.reply)
            with (patch.object(prism, "evaluate", wraps=prism.evaluate) as evaluate,
                  self.assertNoLogs(level="DEBUG"), redirect_stdout(stream), redirect_stderr(stream)):
                with self.assertRaisesRegex(ValueError, "Expected one synthetic text response"):
                    prism.evaluate_fixture_interaction(raw)  # #210 remains narrow
                report = signed.assess_signed_fixture(raw)
            evaluate.assert_called_once_with(self.text)
            self.assertEqual(report["request_sha256"], self.pin["body_sha256"])
            self.assertEqual(report["text_sha256"], self.packet["control_response_sha256"])
            self.assertEqual(report["fixture_usage"], self.reply["usage"])
            self.assertEqual((report["outcome"], report["provenance"]), ("valid_draft", "hand_authored_fixture"))
            self.assertIn("SOURCE_REVIEW_REQUIRED", report["review"])
            self.assertEqual((report["local_attempts"], report["provider_requests"]), (1, 0))
            self.assertIs(report["dispatch_authorized"], False)
            self.assertIsNone(report["invoice_ceiling"])
            self.assertNotIn(MARKER, canonical(report))
            self.assertNotIn("signature", canonical(report))
        self.assertEqual(stream.getvalue(), "")

    def test_cli_emits_only_summary(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), self.assertNoLogs(level="DEBUG"):
            signed.main()
        self.assertEqual(json.loads(out.getvalue()), signed.assess_signed_fixture(wire(self.reply)))
        self.assertNotIn("synthetic_marker", out.getvalue())
        self.assertNotIn(self.packet["control_line"], out.getvalue())
        self.assertEqual(err.getvalue(), "")

    def test_missing_wrong_order_multiple_or_external_steps_are_never_scanned_for_text(self):
        t, m = self.reply["steps"]
        part = m["content"][0]
        for steps in ([], [t], [m], [m, t], [t, t, m], [t, m, m], [t, m, t], [t, {"type": "tool_call"}, m],
                      [{"type": "tool_result", "signature": MARKER}, m], [t, {"type": "function_call"}],
                      [t, {**m, "signature": MARKER}], [t, {**m, "content": [part, part]}],
                      [t, {**m, "content": [{**part, "signature": MARKER}]}],
                      [t, {**m, "content": [{"type": "image", "data": MARKER}]}]):
            self.reject(wire({**self.reply, "steps": steps}))

    def test_no_summaries_unknown_fields_or_unbounded_markers(self):
        t, m = self.reply["steps"]
        for change in ({"summary": None}, {"summary": ""}, {"summary": [{"type": "text", "text": self.text}]},
                       {"content": []}, {"type": "thought_summary"}, {"id": "step_1"}, {"tool": False}):
            self.reject(wire({**self.reply, "steps": [{**t, **change}, m]}))
        self.reject(wire({**self.reply, "steps": [{"type": "thought"}, m]}))
        for value in (None, True, 1, [], {}, "", " ", "a b", "a\n", "a\0", "a\u200b",
                      "a" * (signed.MAX_SIGNATURE_BYTES + 1)):
            self.reject(wire({**self.reply, "steps": [{**t, "signature": value}, m]}))
        t["signature"] = "a" * signed.MAX_SIGNATURE_BYTES
        self.assertEqual(signed.assess_signed_fixture(wire(self.reply))["outcome"], "valid_draft")

    def test_partial_identity_usage_state_and_combined_bounds(self):
        for change in ({"id": "not_fixture"}, {"status": "incomplete"}, {"status": "in_progress"},
                       {"model": "other"}, {"service_tier": "priority"}, {"previous_interaction_id": "other"},
                       {"tools": []}, {"continuation_token": MARKER}, {"usage": None}):
            self.reject(wire({**self.reply, **change}))
        usage = self.reply["usage"]
        for change in ({"total_tool_use_tokens": 1, "total_tokens": 7601},
                       {"total_cached_tokens": 1, "total_tokens": 7601},
                       {"total_thought_tokens": True, "total_tokens": 7501},
                       {"total_thought_tokens": 0, "total_tokens": 7500},
                       {"total_thought_tokens": 5693, "total_tokens": 13193}, {"total_tokens": 7500},
                       {"total_input_tokens": 1048577, "total_tokens": 1051177}, {"other": 0}):
            self.reject(wire({**self.reply, "usage": {**usage, **change}}))
        usage.update(total_thought_tokens=5692, total_tokens=13192)
        self.assertEqual(signed.assess_signed_fixture(wire(self.reply))["fixture_usage"], usage)

    def test_strict_wire_before_normalization(self):
        raw = wire(self.reply)
        padded = raw.ljust(524288)
        self.assertEqual(signed.assess_signed_fixture(padded)["outcome"], "valid_draft")
        for bad in (padded + b" ", raw.decode(), raw[:-1], raw + b"\xff",
                    raw.replace(b'"signature":', b'"signature":"duplicate","signature":'),
                    raw.replace(b'"total_tokens":7600', b'"total_tokens":NaN'),
                    raw.replace(b'"total_tokens":7600', b'"total_tokens":1e999'),
                    raw.replace(MARKER.encode(), b"\\ud800"), b'{"x":' + b"[" * 5000 + b"]" * 5000 + b"}"):
            self.reject(bad)

    def test_local_strict_candidate_failure_is_not_another_attempt(self):
        candidate = copy.deepcopy(self.control)
        candidate["claims"][0]["source_ids"] *= 2
        for text, code in (('{"claims":[],"claims":[]}', "RESPONSE_JSON"), (MARKER, "RESPONSE_JSON"),
                           (canonical(candidate), "CLAIM_REFERENCE"), ("a" * 262145, "RESPONSE_LIMIT")):
            result = signed.assess_signed_fixture(wire(envelope(text)))
            self.assertEqual((result["outcome"], result["local_attempts"]), ("rejected", 1))
            self.assertIn(code, result["issues"])
            self.assertFalse(result["dispatch_authorized"])
            self.assertNotIn(MARKER, canonical(result))

    def test_unchanged_source_hold_for_reversed_science(self):
        wrong = self.text.replace(self.packet["control_line"], self.packet["contradiction"])
        self.assertEqual(sha256(wrong.encode()).hexdigest(), self.packet["contradiction_response_sha256"])
        result = signed.assess_signed_fixture(wire(envelope(wrong)))
        self.assertEqual(result["outcome"], "valid_draft")
        self.assertIn("SOURCE_REVIEW_REQUIRED", result["review"])
        self.assertFalse(result["dispatch_authorized"])

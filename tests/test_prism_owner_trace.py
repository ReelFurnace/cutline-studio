"""Exact private owner entry with socket-denied fake HTTP; no receipt mutation."""
import json
from unittest.mock import patch

import test_prism_owner_test as fixture


class TraceTests(fixture.OwnerTest):
    def traces(self, nonce):
        path = self.controls / f"owner-test-trace-{nonce}.jsonl"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        raw = path.read_bytes()
        rows = [json.loads(line) for line in raw.splitlines()]
        safe_fields = {"phase", "elapsed_ms", "http_status", "response_bytes", "transport_code", "disposition"}
        self.assertLessEqual(len(rows), 9)
        self.assertLessEqual(len(raw), 9 * 256)
        self.assertEqual(len({r["phase"] for r in rows}), len(rows))
        self.assertTrue(all(type(r["elapsed_ms"]) is int and r.keys() <= safe_fields for r in rows))
        self.assertEqual([r["elapsed_ms"] for r in rows], sorted(r["elapsed_ms"] for r in rows))
        for marker in (b"private-error", b"trace-failure-marker", b"synthetic_offline_key_only",
                       b"generativelanguage", nonce.encode(), b'"dummy"'):
            self.assertNotIn(marker, raw)
        return rows, raw

    def test_unauthenticated_offer_creates_no_trace(self):
        self.assertEqual(self.invoke("send"), (1, b"refused\n"))
        self.assertFalse(list(self.controls.glob("owner-test-trace-*")))
        self.assertEqual(self.states(), [])

    def test_success_trace_receipt_and_no_replay(self):
        self.sign()
        self.assertEqual(self.invoke("send"), (0, b"receipt-held\n"))
        rows, raw = self.traces(self.offer["nonce"])
        self.assertEqual([r["phase"] for r in rows], [
            "signature_verified", "reservation_committed", "permit_opening", "http_opening",
            "http_status_observed", "response_validated", "receipt_sealed", "outcome",
        ])
        self.assertEqual(rows[4]["http_status"], 200)
        self.assertEqual(rows[5]["response_bytes"], len(b'{"dummy":true}'))
        self.assertEqual(rows[-1]["disposition"], "receipt_held")
        self.assertEqual(self.states(), [("uncertain", "reserved", 21)])
        self.assertEqual(self.invoke("send"), (1, b"refused\n"))
        self.assertEqual(self.traces(self.offer["nonce"])[1], raw)
        self.assertEqual((self.root / "observations").read_bytes(), b"1")

    def test_truncated_response_records_only_status_and_fixed_error(self):
        location, offer = self.estimate_offer()
        result, packet = self.invoke("describe-estimate")
        self.assertEqual(result, 0)
        fixture.fixture.private(location / "approval.json", {"signature": self.owner.sign(packet).hex()})
        self.assertEqual(self.invoke("send-estimate", reply_behavior="truncated"), (1, b"held\n"))
        rows, _ = self.traces(offer["nonce"])
        self.assertEqual([r["phase"] for r in rows][-3:], ["http_status_observed", "response_refused", "outcome"])
        self.assertEqual(rows[-2]["http_status"], 400)
        self.assertEqual(rows[-2]["transport_code"], "PARTIAL_RESPONSE")
        self.assertEqual(rows[-1]["disposition"], "held")
        self.assertEqual(self.states(), [("uncertain", "reserved", 100)])
        self.assertFalse(list(self.controls.glob("owner-test-reply-*")))
        self.assertEqual((self.root / "observations").read_bytes(), b"1")

    def _check_fault(self, fault, expected_phases):
        self.sign()
        original = fixture.fixture._FAKE
        at = original.index("runpy.run_path")
        injected = "TRACE_FAULT=" + repr(fault) + "\n" + """
import os
original_open, original_write = os.open, os.write
def open_fault(path, flags, *args, **kwargs):
    if TRACE_FAULT == 'open' and isinstance(path, str) and path.startswith('owner-test-trace-'):
        raise PermissionError('trace-failure-marker')
    return original_open(path, flags, *args, **kwargs)
def write_fault(fd, data):
    if TRACE_FAULT == 'flush' and b'"phase":"http_opening"' in data:
        raise OSError('trace-failure-marker')
    return original_write(fd, data)
os.open, os.write = open_fault, write_fault
"""
        with patch.object(fixture.fixture, "_FAKE", original[:at] + injected + original[at:]):
            self.assertEqual(self.invoke("send"), (0, b"receipt-held\n"))
        if expected_phases:
            self.assertEqual([r["phase"] for r in self.traces(self.offer["nonce"])[0]], expected_phases)
        else:
            self.assertFalse(list(self.controls.glob("owner-test-trace-*")))
        self.assertEqual(len(list(self.controls.glob("owner-test-reply-*"))), 1)
        self.assertEqual(self.states(), [("uncertain", "reserved", 21)])
        self.assertEqual(self.invoke("send"), (1, b"refused\n"))
        self.assertEqual((self.root / "observations").read_bytes(), b"1")

    def test_trace_open_failure_does_not_interfere_with_quarantine(self):
        self._check_fault("open", [])

    def test_post_open_trace_append_failure_does_not_drop_receipt(self):
        self._check_fault("flush", ["signature_verified", "reservation_committed", "permit_opening"])

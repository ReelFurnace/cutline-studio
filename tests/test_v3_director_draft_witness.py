"""Deterministic contract examples only; no database, session, network, or authorization."""
from dataclasses import replace
import json
import unittest

from cutline.v3.director_draft_witness import (
    COMMAND_VERSION, MAX_GENERATION, WITNESS_VERSION, DraftWitnessError,
    DraftWitnessEvidence, VerifiedDraftHead, compile_draft_witness, draft_evidence_digest,
)
from cutline.v3.duration_intent import DurationIntent
from cutline.v3.execution import TrustedScope, digest_json


class DirectorDraftWitnessContract(unittest.TestCase):
    def setUp(self):
        self.scope = TrustedScope("owner", "default")
        self.draft = "1" * 32
        self.a = DraftWitnessEvidence(
            self.scope, DurationIntent(None, None), 1800, 870, 900,
            "1" * 64, "2" * 64, "3" * 64, "4" * 64, "5" * 64, "6" * 64, "7" * 64)
        self.first = {"schema_version": COMMAND_VERSION, "request_id": "2" * 32, "draft_id": self.draft,
                      "expected_generation": 0, "expected_head_sha256": None,
                      "evidence_sha256": draft_evidence_digest(self.scope, self.a), "confirmed_freeze_digest_only": True}

    def head(self, result):
        return VerifiedDraftHead(self.scope, self.draft, result["witness"]["generation"], result["witness_sha256"])

    def command(self, head, request_id):
        return {**self.first, "request_id": request_id, "expected_generation": head.generation,
                "expected_head_sha256": head.witness_sha256}

    def refused(self, code, *, command=None, head=None, evidence=None, scope=None):
        with self.assertRaises(DraftWitnessError) as caught:
            compile_draft_witness(self.scope if scope is None else scope, self.first if command is None else command,
                                  head, self.a if evidence is None else evidence)
        self.assertEqual(caught.exception.code, code)

    def test_exact_digest_only_original_null_and_separate_actual_timeline(self):
        result = compile_draft_witness(self.scope, self.first, None, self.a)
        self.assertEqual(result, compile_draft_witness(self.scope, self.first, None, self.a))
        value = result["witness"]
        self.assertEqual(value, {"schema_version": WITNESS_VERSION, "scope": self.scope.to_dict(),
            "draft_id": self.draft, "request_id": self.first["request_id"], "generation": 1,
            "previous_witness_sha256": None, "evidence_sha256": self.first["evidence_sha256"],
            "original_intent": self.a.intent.to_document(),
            "maximum_frames": 1800, "proposed_preferred_frames": 870, "planned_frames": 900, "fps": 30,
            "input_digests": {"draft_sha256": "1" * 64, "source_sha256": "2" * 64, "response_sha256": "3" * 64,
                "manifest_sha256": "4" * 64, "compiled_revision_sha256": "5" * 64,
                "evaluator_policy_sha256": "6" * 64, "capability_sha256": "7" * 64},
            "length_adopted": False, "provider_dispatch_authorized": False})
        self.assertEqual(result["witness_sha256"], digest_json(value))
        for absent in ('"brief"', '"response"', '"raw"', '"price"', '"scope_token"', '"import_id"'):
            self.assertNotIn(absent, json.dumps(result))

    def test_exact_generation_and_predecessor_prevent_aba_after_observed_freezes(self):
        first = self.head(compile_draft_witness(self.scope, self.first, None, self.a))
        b = replace(self.a, draft_sha256="8" * 64, response_sha256="9" * 64)
        second_cmd = {**self.command(first, "3" * 32), "evidence_sha256": draft_evidence_digest(self.scope, b)}
        second = self.head(compile_draft_witness(self.scope, second_cmd, first, b))
        third = self.head(compile_draft_witness(self.scope, self.command(second, "4" * 32), second, self.a))
        self.assertEqual((first.generation, second.generation, third.generation), (1, 2, 3))
        self.assertNotEqual(first.witness_sha256, third.witness_sha256)
        self.refused("DRAFT_WITNESS_STALE", command=second_cmd, head=third, evidence=b)
        self.refused("DRAFT_WITNESS_STALE", command={**self.command(third, "5" * 32),
                    "expected_head_sha256": first.witness_sha256}, head=third)
        self.refused("DRAFT_WITNESS_STALE", command=self.command(first, "6" * 32), head=None)

    def test_scope_and_explicit_confirmation_are_not_carried_by_browser_payload(self):
        self.refused("DRAFT_WITNESS_SCOPE", scope=TrustedScope("member", "default"))
        foreign = TrustedScope("owner", "elsewhere")
        self.refused("DRAFT_WITNESS_SCOPE", evidence=replace(self.a, scope=foreign))
        first = self.head(compile_draft_witness(self.scope, self.first, None, self.a))
        self.refused("DRAFT_WITNESS_SCOPE", command=self.command(first, "3" * 32),
                     head=replace(first, scope=foreign))
        for unknown in ("scope", "raw_response", "import", "confirm_and_pay"):
            self.refused("DRAFT_WITNESS_COMMAND", command={**self.first, unknown: "synthetic"})
        for value in (None, False, 1, "true"):
            self.refused("DRAFT_WITNESS_CONFIRM", command={**self.first, "confirmed_freeze_digest_only": value})

    def test_unsupported_head_evidence_bounds_and_intent_fail_closed(self):
        for n in (True, -1, MAX_GENERATION, 0.0):
            self.refused("DRAFT_WITNESS_HEAD", command={**self.first, "expected_generation": n})
        self.refused("DRAFT_WITNESS_HEAD", command={**self.first, "expected_head_sha256": "0" * 64})
        self.refused("DRAFT_WITNESS_EVIDENCE", evidence=replace(self.a, response_sha256=["3" * 64]))
        self.refused("DRAFT_WITNESS_EVIDENCE_STALE", evidence=replace(self.a, response_sha256="f" * 64))
        self.refused("DRAFT_WITNESS_INTENT", evidence=replace(self.a, intent=DurationIntent(None, 870)))
        self.refused("DRAFT_WITNESS_DURATION", evidence=replace(self.a, intent=DurationIntent(880, None)))
        self.refused("DRAFT_WITNESS_DURATION", evidence=replace(self.a, planned_frames=1801))

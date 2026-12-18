"""Deterministic tests for the pure contract only: no store, route or provider."""
from dataclasses import replace
import json
import unittest

from cutline.v3.director_duration_adoption import (
    BINDING_SCHEMA, COMMAND_SCHEMA, RECEIPT_SCHEMA, DurationAdoptionError,
    DurationAdoptionEvidence, DurationAdoptionPins, compile_adoption_receipt, confirmation_digest,
)
from cutline.v3.director_duration_proposal import SCHEMA as PROPOSAL_SCHEMA
from cutline.v3.duration_intent import DurationIntent, VERSION as INTENT_SCHEMA
from cutline.v3.execution import TrustedScope, digest_json


class DirectorDurationAdoptionContract(unittest.TestCase):
    def setUp(self):
        self.scope = TrustedScope("owner", "default")
        self.evidence = DurationAdoptionEvidence(
            self.scope, DurationIntent(None, None), 1800, 870, 900,
            "1" * 64, "2" * 64, "3" * 64, "4" * 64, "5" * 64, "6" * 64,
            DurationAdoptionPins("7" * 64, "8" * 64, "9" * 64, "a" * 64),
        )
        self.draft_id = "1" * 32
        self.command = {
            "schema_version": COMMAND_SCHEMA, "request_id": "2" * 32, "draft_revision_id": self.draft_id,
            "confirmation_sha256": confirmation_digest(self.scope, self.draft_id, self.evidence),
            "confirmed_use_proposed_length": True,
        }

    def compile(self, *, command=None, evidence=None, scope=None, issued_at=1000):
        return compile_adoption_receipt(
            self.scope if scope is None else scope, self.command if command is None else command,
            self.evidence if evidence is None else evidence, receipt_id="3" * 32, issued_at=issued_at)

    def rejected(self, code, **changes):
        with self.assertRaises(DurationAdoptionError) as caught:
            self.compile(**changes)
        self.assertEqual(caught.exception.code, code)

    def test_exact_receipt_preserves_unset_user_preference_and_separate_plan(self):
        result = self.compile()
        self.assertEqual(self.compile(), result)
        binding = {
            "schema_version": BINDING_SCHEMA, "proposal_schema": PROPOSAL_SCHEMA, "intent_schema": INTENT_SCHEMA,
            "scope": {"account_id": "owner", "workspace_id": "default"}, "draft_revision_id": "1" * 32,
            "original_intent": {"schema_version": INTENT_SCHEMA, "minimum_frames": None, "preferred_frames": None},
            "maximum_frames": 1800, "proposed_preferred_frames": 870, "planned_frames": 900, "fps": 30,
            "input_digests": {"preview_sha256": "1" * 64, "draft_sha256": "2" * 64,
                "source_context_sha256": "3" * 64, "supplied_response_sha256": "4" * 64,
                "validated_manifest_sha256": "5" * 64, "compiled_revision_sha256": "6" * 64},
            "policy_pins": {"proposal_evaluator_sha256": "7" * 64, "intent_reader_sha256": "8" * 64,
                "adoption_compiler_sha256": "9" * 64, "director_policy_sha256": "a" * 64},
        }
        expected = {"schema_version": RECEIPT_SCHEMA, "receipt_id": "3" * 32, "request_id": "2" * 32,
                    "confirmation_sha256": digest_json(binding), "issued_at": 1000, "freshness_ends_at": 1900,
                    "binding": binding, "adopted_preferred_frames": 870, "import_started": False,
                    "provider_dispatch_authorized": False}
        self.assertEqual(result, {"receipt": expected, "receipt_sha256": digest_json(expected)})
        encoded = json.dumps(result)
        for forbidden in ('"supplied_response"', '"sources"', '"brief"', '"payment"', '"authorized_spend_cents"', '"provider_key"'):
            self.assertNotIn(forbidden, encoded)

    def test_explicit_command_and_narrow_shape_cannot_convey_spend_or_provider_material(self):
        for value in (False, 1, "true", None):
            self.rejected("ADOPTION_CONFIRMATION", command={**self.command, "confirmed_use_proposed_length": value})
        for unknown in ("provider_dispatch_authorized", "import", "supplied_response", "scope", "quote", "provider_key"):
            self.rejected("ADOPTION_COMMAND", command={**self.command, unknown: "synthetic-never-retain"})
        for digest in (["1" * 64], "A" * 64, "1" * 64 + "\n", True):
            self.rejected("ADOPTION_STALE", command={**self.command, "confirmation_sha256": digest})

    def test_updated_scope_source_policy_output_or_authoring_revision_invalidates_confirmation(self):
        foreign = TrustedScope("owner", "elsewhere")
        self.rejected("ADOPTION_SCOPE", scope=foreign)
        self.rejected("ADOPTION_SCOPE", evidence=replace(self.evidence, scope=foreign))
        for field in ("preview_sha256", "draft_sha256", "source_context_sha256",
                      "supplied_response_sha256", "validated_manifest_sha256", "compiled_revision_sha256"):
            with self.subTest(field=field):
                self.rejected("ADOPTION_STALE", evidence=replace(self.evidence, **{field: "f" * 64}))
        for field in ("proposal_evaluator_sha256", "intent_reader_sha256", "adoption_compiler_sha256", "director_policy_sha256"):
            with self.subTest(pin=field):
                self.rejected("ADOPTION_STALE", evidence=replace(
                    self.evidence, pins=replace(self.evidence.pins, **{field: "f" * 64})))
        self.rejected("ADOPTION_STALE", evidence=replace(self.evidence, planned_frames=901))
        self.rejected("ADOPTION_STALE", evidence=replace(self.evidence, proposed_frames=871))
        self.rejected("ADOPTION_STALE", evidence=replace(self.evidence, maximum_frames=1799))
        # Equal source bytes at a new authoring revision do not resurrect the original proof.
        self.rejected("ADOPTION_STALE", command={**self.command, "draft_revision_id": "4" * 32})

    def test_malformed_bounds_explicit_preference_and_untrusted_clock_fail(self):
        self.rejected("ADOPTION_ORIGINAL_INTENT", evidence=replace(self.evidence, intent=DurationIntent(None, 870)))
        self.rejected("ADOPTION_DURATION", evidence=replace(self.evidence, intent=DurationIntent(880, None)))
        self.rejected("ADOPTION_DURATION", evidence=replace(self.evidence, planned_frames=1801))
        self.rejected("ADOPTION_DURATION", evidence=replace(self.evidence, maximum_frames=True))
        for time in (True, -1, 0, 1000.0, 1 << 53):
            self.rejected("ADOPTION_CLOCK", issued_at=time)
        # Issuance time is a trusted input; this pure package does not decide expiry or replay.
        self.assertEqual(self.compile(issued_at=1900)["receipt"]["freshness_ends_at"], 2800)

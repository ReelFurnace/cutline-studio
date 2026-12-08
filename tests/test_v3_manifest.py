"""Boundary tests for offline drafts; fixtures are not live-media evidence."""

import copy
from dataclasses import replace
from decimal import Decimal, Inexact, Rounded, ROUND_DOWN, localcontext
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from cutline.v3.manifest import (
    CapabilityProfile, Limits, ModeCapability, manifest_json_schema,
    parse_and_validate_manifest,
)


FIXTURES = Path(__file__).parent / "fixtures" / "v3_manifest"


def fixture(count=2):
    return json.loads((FIXTURES / f"{count}_shots.json").read_text())


def profile(**changes):
    base = CapabilityProfile(
        profile_id="fixture-video", revision="fixture-1", provider="fixture", model="offline-video",
        modes=(ModeCapability("text_to_video", 90, 450, 30, 0, 0),
               ModeCapability("reference", 90, 450, 30, 1, 6),
               ModeCapability("first_last", 90, 300, 30, 2, 2)),
        output_usd_per_second=Decimal("0.08"),
    )
    return replace(base, **changes)


class ManifestTests(unittest.TestCase):
    def validate(self, candidate, **options):
        selected = options.pop("profile", profile())
        return parse_and_validate_manifest(
            json.dumps(candidate), capabilities={selected.profile_id: selected}, **options)

    def assert_error(self, candidate, code, **options):
        result = self.validate(candidate, **options)
        self.assertFalse(result.valid)
        self.assertIsNone(result.manifest)
        self.assertIn(code, [issue.code for issue in result.issues], result.to_dict())
        return result

    def test_same_duration_accepts_two_four_seven_shots_and_independent_audio(self):
        for count in (2, 4, 7):
            with self.subTest(count=count):
                candidate = fixture(count)
                result = self.validate(candidate)
                self.assertTrue(result.valid, result.to_dict())
                self.assertEqual(len(result.manifest["shots"]), count)
                self.assertEqual(result.manifest["timeline"]["duration_frames"], 900)
                self.assertIsNone(result.manifest["audio"][0]["measured_duration_frames"])
                self.assertEqual(result.manifest["timeline"]["audio"][0]["duration_frames"], 600)
                self.assertFalse(result.to_dict()["executable"])

    def test_target_is_a_preference_and_minimum_is_optional(self):
        candidate = fixture()
        candidate["duration_policy"]["target_frames"] = 1200
        self.assertTrue(self.validate(candidate).valid)
        candidate["duration_policy"]["minimum_frames"] = 930
        self.assert_error(candidate, "DURATION_POLICY")

    def test_policy_rejects_floor_above_target_and_target_above_maximum(self):
        candidate = fixture()
        candidate["duration_policy"]["minimum_frames"] = 1000
        self.assert_error(candidate, "DURATION_POLICY")
        candidate["duration_policy"].update(minimum_frames=None, target_frames=1800, maximum_frames=1200)
        self.assert_error(candidate, "DURATION_POLICY")

    def test_types_are_exact_including_bool_as_integer(self):
        for invalid in (True, False, 900.0, "900", None, [], {}):
            with self.subTest(value=repr(invalid)):
                candidate = fixture()
                candidate["timeline"]["duration_frames"] = invalid
                self.assert_error(candidate, "INVALID_TYPE")

    def test_duplicate_json_keys_and_nonfinite_numbers_fail_before_schema(self):
        cases = [('{"schema_version":"cutline.v3","schema_version":"cutline.v3"}', "DUPLICATE_KEY"),
                 ('{"nested":{"same":1,"same":2}}', "DUPLICATE_KEY")]
        for literal in ("NaN", "Infinity", "-Infinity", "1e999999"):
            cases.append(('{"bad":' + literal + '}', "NON_FINITE_NUMBER"))
        for payload, code in cases:
            with self.subTest(payload=payload):
                result = parse_and_validate_manifest(payload, capabilities={})
                self.assertEqual(result.issues[0].code, code)

    def test_payload_byte_limits_include_multibyte_text(self):
        for payload in (" " * 262145, "é" * 131073, b" " * 262145):
            result = parse_and_validate_manifest(payload, capabilities={})
            self.assertEqual(result.issues[0].code, "PAYLOAD_TOO_LARGE")

    def test_deep_json_and_giant_integers_do_not_escape_as_exceptions(self):
        for payload, code in [("[" * 10000 + "0" + "]" * 10000, "NESTING_LIMIT"),
                              ('{"integer":' + "9" * 10000 + "}", "INVALID_JSON")]:
            result = parse_and_validate_manifest(payload, capabilities={})
            self.assertEqual(result.issues[0].code, code)
        candidate = fixture()
        candidate["events"][0]["description"] = "Escaped braces {[ inside quoted text ]} and a \\\" quotation."
        self.assertTrue(self.validate(candidate).valid)

    def test_invalid_utf8_and_lone_surrogates_are_rejected(self):
        for payload in (b"\xff", "\ud800", '{"bad":"\\ud800"}', '{"\\udfff":"bad"}'):
            result = parse_and_validate_manifest(payload, capabilities={})
            self.assertEqual(result.issues[0].code, "INVALID_UTF8")

    def test_unknown_fields_and_parse_errors_do_not_echo_sensitive_payload(self):
        secret = "DO_NOT_ECHO_PROVIDER_SECRET"
        candidate = fixture()
        candidate[secret] = secret
        result = self.assert_error(candidate, "UNEXPECTED_FIELD")
        self.assertNotIn(secret, json.dumps(result.to_dict()))
        result = parse_and_validate_manifest('{"' + secret, capabilities={})
        self.assertNotIn(secret, json.dumps(result.to_dict()))
        self.assertEqual(result.issues[0].code, "INVALID_JSON")

    def test_unknown_versions_never_reinterpret_legacy_content(self):
        candidate = fixture()
        for version in ("legacy", "cutline.v4", None, 3):
            candidate["schema_version"] = version
            self.assert_error(candidate, "UNSUPPORTED_VERSION")

    def test_identifiers_and_required_text_are_bounded_and_nonblank(self):
        for value in ("../other-tenant", "UPPERCASE", "has space", "a" * 65, "id\n"):
            candidate = fixture()
            candidate["shots"][0]["id"] = value
            self.assert_error(candidate, "INVALID_IDENTIFIER")
        candidate = fixture()
        candidate["shots"][0]["prompt"] = " \t\n"
        self.assert_error(candidate, "EMPTY_TEXT")

    def test_ids_are_globally_unique_and_references_have_correct_kinds(self):
        candidate = fixture()
        candidate["audio"][0]["id"] = "shot_0"
        self.assert_error(candidate, "DUPLICATE_ID")
        mutations = [lambda m: m["shots"][0].update(scene_id="absent"),
                     lambda m: m["shots"][0].update(event_ids=["subject"]),
                     lambda m: m["timeline"]["audio"][0].update(audio_id="shot_0"),
                     lambda m: m["shots"][0]["generation"].update(reference_asset_ids=["absent"])]
        for mutate in mutations:
            candidate = fixture()
            mutate(candidate)
            self.assert_error(candidate, "DANGLING_REFERENCE")

    def test_scene_membership_and_coverage_are_explicit(self):
        candidate = fixture(4)
        candidate["shots"][0]["scene_id"] = "scene_1"
        self.assert_error(candidate, "SCENE_MEMBERSHIP")
        candidate = fixture()
        candidate["events"].append({"id": "uncovered", "description": "An unrepresented event.",
                                    "repeat_of": None, "repeat_reason": None})
        self.assert_error(candidate, "UNCOVERED_EVENT")
        candidate = fixture()
        candidate["scenes"].append({"id": "unused", "event_ids": ["event_0"], "description": "Unused scene."})
        self.assert_error(candidate, "EMPTY_SCENE")

    def test_dependencies_reject_cycles_self_edges_and_forbidden_kinds(self):
        candidate = fixture()
        candidate["shots"][0]["depends_on"] = ["shot_1"]
        candidate["shots"][1]["depends_on"] = ["shot_0"]
        self.assert_error(candidate, "DEPENDENCY_CYCLE")
        candidate["shots"][0]["depends_on"] = ["shot_0"]
        self.assert_error(candidate, "SELF_DEPENDENCY")
        candidate = fixture()
        candidate["audio"][0]["depends_on"] = ["shot_0"]
        self.assert_error(candidate, "DEPENDENCY_KIND")

    def reference_candidate(self):
        candidate = fixture()
        candidate["assets"] = [{"id": "last_frame", "kind": "image", "revision_id": "revision_1",
                                "sha256": None, "producer_id": "shot_0", "entity_ids": ["subject"]}]
        candidate["shots"][1]["generation"].update(mode="reference", reference_asset_ids=["last_frame"])
        candidate["shots"][1]["depends_on"] = ["shot_0"]
        return candidate

    def test_generated_reference_dependencies_and_revisions_are_enforced(self):
        candidate = self.reference_candidate()
        self.assertTrue(self.validate(candidate).valid)
        candidate["shots"][1]["depends_on"] = []
        self.assert_error(candidate, "REFERENCE_DEPENDENCY")
        candidate = self.reference_candidate()
        candidate["assets"][0]["revision_id"] = "old_revision"
        self.assert_error(candidate, "REFERENCE_REVISION")
        candidate = self.reference_candidate()
        candidate["assets"][0]["sha256"] = "a" * 64
        self.assert_error(candidate, "FABRICATED_ASSET_DIGEST")

    def test_external_reference_can_be_relevant_without_forcing_previous_shot(self):
        candidate = self.reference_candidate()
        candidate["assets"][0].update(producer_id=None, revision_id="reference_2", sha256="b" * 64)
        candidate["shots"][1]["depends_on"] = []
        self.assertTrue(self.validate(candidate).valid)
        candidate["entities"].append({"id": "other_subject", "description": "Another character."})
        candidate["assets"][0]["entity_ids"] = ["other_subject"]
        self.assert_error(candidate, "IRRELEVANT_REFERENCE")

    def test_primary_track_gaps_overlaps_and_out_of_source_trims_fail(self):
        for start, code in ((451, "TIMELINE_GAP"), (449, "TIMELINE_OVERLAP")):
            candidate = fixture()
            candidate["timeline"]["video"][1]["start_frame"] = start
            self.assert_error(candidate, code)
        candidate = fixture()
        candidate["timeline"]["video"][0]["source_in_frame"] = 1
        self.assert_error(candidate, "ILLEGAL_TRIM")
        candidate = fixture()
        candidate["audio"][0]["measured_duration_frames"] = 599
        self.assert_error(candidate, "ILLEGAL_TRIM")
        candidate = fixture()
        candidate["timeline"]["audio"][1]["duration_frames"] = 299
        self.assert_error(candidate, "TIMELINE_COVERAGE")

    def test_silence_is_explicit_and_not_mistaken_for_missing_narration(self):
        candidate = fixture()
        for segment in candidate["audio"]:
            segment.update(kind="silence", text="")
        self.assertTrue(self.validate(candidate).valid)
        candidate["audio"][0]["text"] = "Unintended words."
        self.assert_error(candidate, "AUDIO_INTENT")
        candidate = fixture()
        candidate["audio"][0]["text"] = ""
        self.assert_error(candidate, "AUDIO_INTENT")

    def test_capability_checks_distinguish_model_mode_duration_and_size(self):
        mutations = [(lambda g: g.update(capability_id="unknown"), "UNKNOWN_CAPABILITY"),
                     (lambda g: g.update(mode="undocumented_extension"), "UNSUPPORTED_MODE"),
                     (lambda g: g.update(duration_frames=451), "CAPABILITY_DURATION"),
                     (lambda g: g.update(width=1280, height=720), "CAPABILITY_SIZE"),
                     (lambda g: g.update(mode="reference"), "CAPABILITY_REFERENCES")]
        for mutate, code in mutations:
            candidate = fixture()
            mutate(candidate["shots"][0]["generation"])
            self.assert_error(candidate, code)
        candidate = fixture()
        candidate["assets"] = [{"id": f"ref_{i}", "kind": "image", "revision_id": "reference_1",
                                "sha256": None, "producer_id": None, "entity_ids": ["subject"]} for i in range(2)]
        candidate["shots"][0]["generation"].update(mode="first_last", reference_asset_ids=["ref_0", "ref_1"])
        self.assert_error(candidate, "CAPABILITY_DURATION")

    def test_duplicate_content_requires_intent_and_repetition_graph_is_acyclic(self):
        candidate = fixture()
        candidate["shots"][1]["prompt"] = candidate["shots"][0]["prompt"]
        self.assert_error(candidate, "UNDECLARED_REPETITION")
        candidate["shots"][1].update(repeat_of="shot_0", repeat_reason="Return to the opening motif.")
        self.assertTrue(self.validate(candidate).valid)
        candidate["shots"][0].update(repeat_of="shot_1", repeat_reason="Circular motif is invalid as a reference.")
        self.assert_error(candidate, "REPETITION_CYCLE")

    def test_declared_recurrence_is_independent_of_collection_order(self):
        candidate = fixture()
        for kind, field in (("shots", "prompt"), ("events", "description")):
            original, repeated = candidate[kind]
            repeated[field] = original[field]
            repeated.update(repeat_of=original["id"], repeat_reason="Return to the established motif.")
        placements = copy.deepcopy(candidate["timeline"])
        for reverse_shots, reverse_events in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(shots=reverse_shots, events=reverse_events):
                reordered = copy.deepcopy(candidate)
                if reverse_shots:
                    reordered["shots"].reverse()
                if reverse_events:
                    reordered["events"].reverse()
                result = self.validate(reordered)
                self.assertTrue(result.valid, result.to_dict())
                self.assertEqual(result.manifest["timeline"], placements)
                for kind in ("shots", "events"):
                    for record in reordered[kind]:
                        record.update(repeat_of=None, repeat_reason=None)
                invalid = self.assert_error(reordered, "UNDECLARED_REPETITION")
                self.assertEqual({issue.item_id for issue in invalid.issues
                                  if issue.code == "UNDECLARED_REPETITION"}, {"shot_1", "event_1"})

    def test_recurring_entity_changes_need_explicit_transformations(self):
        candidate = fixture()
        state = candidate["shots"][1]["entity_states"][0]
        state["end_state"] = "adult moth"
        self.assert_error(candidate, "UNDECLARED_TRANSFORMATION")
        state["change_reason"] = "Show the planned metamorphosis."
        self.assertTrue(self.validate(candidate).valid)
        state.update(start_state="adult moth", end_state="adult moth", change_reason=None)
        self.assert_error(candidate, "ENTITY_DISCONTINUITY")

    def test_unused_or_reused_generated_sources_are_rejected(self):
        candidate = fixture()
        candidate["timeline"]["video"][1]["shot_id"] = "shot_0"
        self.assert_error(candidate, "SOURCE_PLACEMENT")

    def test_resource_limits_are_ceilings_and_can_be_tightened(self):
        self.assert_error(fixture(7), "RESOURCE_LIMIT", limits=Limits(max_shots=6))
        candidate = fixture()
        candidate["shots"] = candidate["shots"] * 13
        self.assert_error(candidate, "RESOURCE_LIMIT")
        candidate = fixture()
        candidate["audio"] = candidate["audio"] * 17
        self.assert_error(candidate, "RESOURCE_LIMIT")

    def test_decimal_quote_applies_per_shot_minimum_and_billing_increment(self):
        result = self.validate(fixture(4), profile=profile(billing_increment_frames=120, minimum_billable_frames=300))
        self.assertTrue(result.valid, result.to_dict())
        self.assertEqual([shot.billable_frames for shot in result.quote.shots], [360] * 4)
        self.assertEqual(result.quote.video_usd, Decimal("3.840000"))
        self.assertFalse(result.quote.complete)
        self.assertFalse(result.quote.to_dict()["is_reservation"])
        self.assertFalse(result.quote.to_dict()["authorizes_dispatch"])
        self.assertIn("narration", result.quote.missing_components)

    def test_missing_prices_never_become_zero_or_complete(self):
        result = self.validate(fixture(), profile=profile(output_usd_per_second=None), authorized_budget_usd=Decimal("0"))
        self.assertTrue(result.valid)
        self.assertIsNone(result.quote.video_usd)
        self.assertFalse(result.quote.complete)
        self.assertIn("video_output_pricing", result.quote.missing_components)

    def test_quote_and_budget_check_ignore_ambient_decimal_context(self):
        selected = profile(output_usd_per_second=Decimal("0.09"))
        baseline = self.validate(fixture(), profile=selected, authorized_budget_usd=Decimal("2.65"))
        self.assertEqual(baseline.quote.video_usd, Decimal("2.700000"))
        self.assertFalse(baseline.valid)
        with localcontext() as context:
            context.prec = 2
            context.rounding = ROUND_DOWN
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            actual = self.validate(fixture(), profile=selected, authorized_budget_usd=Decimal("2.65"))
        self.assertEqual(actual.to_dict(), baseline.to_dict())

    def test_known_video_estimate_can_reject_but_never_authorize_budget(self):
        self.assert_error(fixture(), "ESTIMATE_EXCEEDS_BUDGET", authorized_budget_usd=Decimal("2.39"))
        result = self.validate(fixture(), authorized_budget_usd=Decimal("2.40"))
        self.assertTrue(result.valid)
        self.assertFalse(result.quote.complete)
        self.assertFalse(result.to_dict()["executable"])
        self.assertTrue({"planning", "video_inputs", "provider_text_outputs", "rendering",
                         "storage", "export"}.issubset(result.quote.missing_components))
        for invalid in (2.4, Decimal("NaN"), Decimal("Infinity"), Decimal("-1")):
            self.assert_error(fixture(), "INVALID_CONFIGURATION", authorized_budget_usd=invalid)

    def test_digest_is_deterministic_and_covers_profile_and_limit_context(self):
        candidate = fixture()
        first = self.validate(candidate)
        reordered = parse_and_validate_manifest(json.dumps(candidate, sort_keys=True, indent=4),
                                                capabilities={"fixture-video": profile()})
        self.assertEqual(first.digest, reordered.digest)
        self.assertNotEqual(first.digest, self.validate(candidate, profile=profile(revision="fixture-2")).digest)
        self.assertNotEqual(first.digest, self.validate(candidate, limits=Limits(version="draft-limits-2")).digest)
        self.assertEqual(dict(first.capability_revisions), {"fixture-video": "fixture-1"})

    def test_public_manifest_and_schema_copies_cannot_change_validated_state(self):
        result = self.validate(fixture())
        digest = result.digest
        result.manifest["shots"][0]["generation"]["duration_frames"] = 1
        result.to_dict()["manifest"]["timeline"]["duration_frames"] = 1
        self.assertEqual(result.manifest["shots"][0]["generation"]["duration_frames"], 450)
        self.assertEqual(result.manifest["timeline"]["duration_frames"], 900)
        self.assertEqual(result.digest, digest)
        schema = manifest_json_schema()
        schema["properties"]["stage"]["enum"].append("execution")
        self.assertEqual(manifest_json_schema()["properties"]["stage"]["enum"], ["draft"])

    def test_error_output_is_deterministic_and_bounded(self):
        candidate = fixture(7)
        for shot in candidate["shots"]:
            for key in list(shot):
                shot[key] = None
        first = self.validate(candidate, limits=Limits(max_issues=5))
        second = self.validate(candidate, limits=Limits(max_issues=5))
        self.assertEqual(len(first.issues), 5)
        self.assertEqual(first.to_dict(), second.to_dict())

    def test_generated_dependency_boundaries_accept_chains_and_reject_rings(self):
        for count in (5, 7, 11, 20):
            candidate = fixture()
            candidate["events"] = candidate["events"][:1]
            candidate["scenes"][0]["event_ids"] = ["event_0"]
            candidate["shots"] = [copy.deepcopy(candidate["shots"][0]) for _ in range(count)]
            candidate["timeline"]["video"] = []
            total = 90 * count
            candidate["duration_policy"].update(target_frames=total)
            candidate["timeline"]["duration_frames"] = total
            candidate["audio"] = [{"id": "quiet", "kind": "silence", "text": "",
                                    "planned_duration_frames": total, "measured_duration_frames": None, "depends_on": []}]
            candidate["timeline"]["audio"] = [{"id": "quiet_placement", "audio_id": "quiet", "start_frame": 0,
                                              "duration_frames": total, "source_in_frame": 0}]
            for index, shot in enumerate(candidate["shots"]):
                shot.update(id=f"shot_{index}", prompt=f"Distinct narrative camera view {index}.",
                            depends_on=[] if index == 0 else [f"shot_{index - 1}"])
                shot["generation"]["duration_frames"] = 90
                candidate["timeline"]["video"].append({"id": f"video_{index}", "shot_id": shot["id"],
                                                        "start_frame": index * 90, "duration_frames": 90, "source_in_frame": 0})
            with self.subTest(count=count):
                self.assertTrue(self.validate(candidate).valid)
                candidate["shots"][0]["depends_on"] = [f"shot_{count - 1}"]
                self.assert_error(candidate, "DEPENDENCY_CYCLE")

    def test_all_execution_candidates_fail_closed_with_no_io(self):
        candidates = [fixture(count) for count in (2, 4, 7)]
        candidates.append({"schema_version": "legacy", "api_key": "must-not-leak"})
        payloads = [json.dumps(candidate) for candidate in candidates] + ["{}", "[", "NaN"]
        with patch("builtins.open", side_effect=AssertionError("file I/O forbidden")), \
             patch("socket.socket", side_effect=AssertionError("network forbidden")), \
             patch("urllib.request.urlopen", side_effect=AssertionError("provider dispatch forbidden")):
            for payload in payloads:
                result = parse_and_validate_manifest(payload, capabilities={"fixture-video": profile()}, require_execution=True)
                self.assertFalse(result.valid)
                self.assertEqual(result.issues[0].code, "EXECUTION_NOT_SUPPORTED")
        candidate = fixture()
        candidate["stage"] = "execution"
        self.assert_error(candidate, "EXECUTION_NOT_SUPPORTED")


if __name__ == "__main__":
    unittest.main()

"""Fresh-run authoring and the old reader remain separate contracts."""
import copy
import json
from pathlib import Path
import unittest

from cutline.v3.api import APIError, API_VERSION, V3API, read_json
from cutline.v3.duration_intent import DurationIntent, DurationIntentError, VERSION
from cutline.v3.manifest import parse_and_validate_manifest
from cutline.v3.registry import offline_profiles


def doc(minimum=None, preference=None):
    return {"schema_version": VERSION, "minimum_frames": minimum, "preferred_frames": preference}


class DurationIntentTests(unittest.TestCase):
    def test_round_trip_preserves_input_and_advisory_target(self):
        for minimum, preferred in ((None, None), (1350, 900), (1350, None), (None, 6000)):
            wire = doc(minimum, preferred)
            intent = DurationIntent.from_document(read_json(json.dumps(wire).encode()))
            self.assertEqual(intent.to_document(), wire)
            wire["minimum_frames"] = 1
            self.assertEqual(intent.minimum_frames, minimum)
            self.assertEqual(intent.assess(1597).shortfall_frames, None if minimum is None else 0)

    def test_floor_and_current_legacy_frame_range_are_independent(self):
        for floor, candidate, missing, legacy_range in (
            (1350, 1597, 0, True), (1350, 1349, 1, True), (1800, 1800, 0, True),
            (1801, 1800, 1, True), (1801, 1801, 0, False), (1830, 1831, 0, False),
            (None, 449, None, False), (None, 450, None, True), (1, 1, 0, False),
        ):
            with self.subTest(floor=floor, candidate=candidate):
                assessment = DurationIntent(floor, 900).assess(candidate)
                self.assertEqual((assessment.shortfall_frames, assessment.planned_frames_in_legacy_range),
                                 (missing, legacy_range))

    def test_input_cannot_supply_maximum_profile_or_dispatch_authority(self):
        for extra in ("maximum_frames", "target_frames", "limits", "profile", "provider_dispatch_authorized"):
            with self.subTest(extra=extra), self.assertRaises(DurationIntentError) as err:
                DurationIntent.from_document({**doc(1350), extra: 1})
            self.assertEqual(err.exception.code, "INTENT_FIELDS")
        with self.assertRaises(DurationIntentError) as err:
            DurationIntent.from_document({**doc(), "schema_version": "cutline.duration-intent.v2"})
        self.assertEqual(err.exception.code, "INTENT_VERSION")
        with self.assertRaises(APIError) as err:
            read_json(b'{"schema_version":"cutline.duration-intent.v1","minimum_frames":1350,"minimum_frames":1,"preferred_frames":null}')
        self.assertEqual(err.exception.code, "INVALID_JSON")

    def test_positive_exact_json_integers_only(self):
        for value in (True, False, 0, -1, "10", 900.0, 2**53, []):
            for args in ((None, value), (value, None)):
                with self.assertRaises(DurationIntentError):
                    DurationIntent(*args)
            with self.assertRaises(DurationIntentError):
                DurationIntent(None, None).assess(value)
        self.assertEqual(DurationIntent(2**53-1, None).assess(1).shortfall_frames, 2**53-2)

    def test_real_manifest_and_admit_readers_never_treat_intent_as_execution(self):
        fixture = Path(__file__).parent / "fixtures" / "v3_manifest" / "2_shots.json"
        legacy = json.loads(fixture.read_text())
        legacy["duration_policy"].update(minimum_frames=600, target_frames=900, maximum_frames=1050)
        validate = lambda value: parse_and_validate_manifest(json.dumps(value), capabilities=offline_profiles())
        self.assertTrue(validate(legacy).valid)
        with self.assertRaises(DurationIntentError):
            DurationIntent.from_document(legacy["duration_policy"])
        candidate = copy.deepcopy(legacy)
        candidate["duration_policy"] = doc(600, 900)
        self.assertFalse(validate(candidate).valid)
        self.assertEqual(legacy["duration_policy"]["maximum_frames"], 1050)
        with self.assertRaises(APIError) as err:
            V3API.admit(None, {"api_version": API_VERSION, "plan_id": "plan_"+"0"*32, "request_id": "fixture",
                               "confirmed_offline": True, "duration_intent": doc(1830)})
        self.assertEqual((err.exception.status, err.exception.code), (400, "REQUEST_FIELDS"))

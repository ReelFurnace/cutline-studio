"""Offline contract evidence; no provider calls or admission permissions."""
import unittest
from unittest.mock import patch
from dataclasses import replace

from cutline.v3.motion_capabilities import REVISION, offline_rejection, snapshot, source_seconds
from cutline.v3.execution import digest_json
from cutline.v3.registry import REGISTRY_VERSION, public_registry
from test_v3_provider_adapters import identity, prepared
from cutline.v3.provider_adapters import AdapterError, PreparedRequest, pricing_inputs


class MotionCapabilityTests(unittest.TestCase):
    def test_snapshot_is_backward_compatible_redacted_and_not_mutable_by_the_caller(self):
        result = public_registry()
        self.assertEqual(result["schema_version"], "cutline.capabilities.v1")
        self.assertEqual(result["revision"], REGISTRY_VERSION)
        self.assertNotIn("motion_contract", result)
        contract = snapshot()
        self.assertFalse(contract["dispatch_authorized"])
        self.assertEqual(contract["evidence"]["account_entitlement"], "unverified")
        self.assertIsNone(contract["pricing"]["maximum_microusd"])
        contract["modes"]["extend"]["offline_adapter"] = True
        self.assertFalse(snapshot()["modes"]["extend"]["offline_adapter"])

    def test_documented_modes_are_separate_and_none_grants_dispatch(self):
        modes = snapshot()["modes"]
        self.assertEqual(modes["image_to_video"]["starting_images"], 1)
        self.assertEqual(modes["reference_to_video"]["reference_images_max"], 6)
        short, long = modes["reference_to_video"]["reference_videos_by_output_length"]
        self.assertEqual((short["max_seconds"], short["maximum_videos"]), (10, 3))
        self.assertEqual((long["min_seconds"], long["maximum_videos"], long["maximum_each_input_seconds"]),
                         (11, 1, 3))
        self.assertEqual(modes["first_last_frame"]["maximum_seconds"], 10)
        self.assertEqual(modes["extend"]["maximum_seconds"], 10)
        self.assertFalse(modes["extend"]["uploaded_talking_clip_add_dialogue"])
        self.assertEqual(modes["edit"]["maximum_input_seconds"], 15)
        for mode, evidence in modes.items():
            with self.subTest(mode=mode):
                self.assertFalse(evidence["dispatch_authorized"])
                self.assertEqual(evidence["offline_adapter"], mode == "text_to_video")

    def test_old_wire_and_persisted_evidence_are_retained_and_unsupported_new_pin_holds(self):
        current = prepared()
        self.assertEqual(current.motion_contract_revision, REVISION)
        self.assertEqual(current.to_dict()["schema_version"], "cutline.omni-request.v2")
        prior = replace(current, motion_contract_revision=None)
        prior = replace(prior, digest=digest_json(prior.content()))
        prior_record = prior.to_dict()
        self.assertNotIn("motion_contract_revision", prior_record)
        self.assertEqual(PreparedRequest.from_dict(prior_record).to_dict(), prior_record)
        self.assertEqual(prior.body, current.body)
        self.assertNotEqual(prior.digest, current.digest)
        altered = {**current.to_dict(), "motion_contract_revision": "unknown"}
        with self.assertRaises(AdapterError) as hold:
            PreparedRequest.from_dict(altered)
        self.assertEqual(hold.exception.code, "UNSUPPORTED_PIN")

    def test_adapter_and_output_component_use_exact_purchased_duration(self):
        with patch("socket.socket", side_effect=AssertionError("offline request shaping only")):
            for seconds in (3, 8, 14, 15):
                with self.subTest(seconds=seconds):
                    request = prepared(duration_seconds=seconds)
                    self.assertEqual(PreparedRequest.from_dict(request.to_dict()), request)
                    result = pricing_inputs(request)
                    self.assertEqual(result["known_video_output_microusd"], 69504 * seconds)
                    self.assertFalse(result["final_trim_is_billing_basis"])
                    self.assertFalse(result["authorizes_dispatch"])
                    self.assertIsNone(result["maximum_microusd"])
        self.assertIsNone(source_seconds(421))
        self.assertEqual(source_seconds(420), 14)

    def test_invalid_mode_duration_size_and_extra_inputs_do_not_reach_transport(self):
        cases = (
            ({"mode": "image_to_video"}, "MODE_UNIMPLEMENTED"),
            ({"mode": "reference_to_video"}, "MODE_UNIMPLEMENTED"),
            ({"mode": "first_last_frame", "duration_seconds": 14}, "MODE_UNIMPLEMENTED"),
            ({"mode": "extend", "duration_seconds": 14}, "MODE_UNIMPLEMENTED"),
            ({"mode": "edit", "dialogue": True}, "REQUEST_FIELDS"),
            ({"duration_seconds": True}, "UNSUPPORTED_DURATION"),
            ({"duration_seconds": 2}, "UNSUPPORTED_DURATION"),
            ({"duration_seconds": 16}, "UNSUPPORTED_DURATION"),
            ({"width": 1280, "height": 720}, "UNSUPPORTED_SIZE"),
            ({"reference_asset_ids": ["fictional"]}, "REQUEST_FIELDS"),
        )
        with (patch("socket.socket", side_effect=AssertionError("no network")),
              patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch"))):
            for overrides, code in cases:
                with self.subTest(overrides=overrides), self.assertRaises(AdapterError) as error:
                    prepared(**overrides)
                self.assertEqual(error.exception.code, code)
            for changed_pin in ({"capability_revision": "undocumented"}, {"model": "changed-model"},
                                {"api_revision": "other-api"}, {"adapter_revision": "other-adapter"}):
                with self.subTest(changed_pin=changed_pin), self.assertRaises(AdapterError) as error:
                    identity(**changed_pin)
                self.assertEqual(error.exception.code, "UNSUPPORTED_PIN")
        self.assertEqual(offline_rejection(mode="text_to_video", duration_seconds=14, width=720,
                                           height=1280, references=1).code, "UNSUPPORTED_REFERENCES")

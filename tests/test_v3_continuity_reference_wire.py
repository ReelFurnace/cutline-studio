"""Bridge real scoped selection to a documented input shape, never to a sender."""
import base64
from hashlib import sha256
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.continuity import ContinuityService, MAX_REFERENCE_BYTES
from cutline.v3.execution import canonical, compile_execution
from cutline.v3.motion_capabilities import snapshot
from cutline.v3.provider_adapters import AdapterError, ProviderIdentity, prepare_omni_request
from cutline.v3.registry import documented_profiles
from cutline.v3.store import V3Store
import test_v3_continuity as selector


SPEC = json.loads((Path(__file__).parent / "fixtures" / "v3_continuity"
                   / "omni_subject_reference_candidate_v1.json").read_text(encoding="utf-8"))


class ReferenceInputEvidenceTests(unittest.TestCase):
    image = selector.ContinuityTests.image
    review = selector.ContinuityTests.review
    populate = selector.ContinuityTests.populate
    bind = selector.ContinuityTests.bind
    assertCode = selector.ContinuityTests.assertCode

    def setUp(self):
        self.no_socket = self.enterContext(patch("socket.socket", side_effect=AssertionError("No network in reference fixture")))
        selector.ContinuityTests.setUp(self)
        self.populate()
        approvals = tuple(approval.revision_id for name, approval in self.approvals.items()
                          if name not in SPEC["excluded_approval_names"])
        self.bound = self.bind(revisions=approvals)
        self.reopened = ContinuityService(V3Store(Store(self.legacy.root, require_existing=True), self.scope))

    def fixture_inputs(self, binding, shot_id):
        """Project the exact ordered inputs in this disposable test only.

        Return plain JSON, not a PreparedRequest, provider/graph envelope,
        executable mode pin, or consent record. Only this fixture calls it.
        """
        shot = next(shot for shot in binding.manifest["shots"] if shot["id"] == shot_id)
        selected = next(item for item in binding.document["shots"] if item["shot_id"] == shot_id)
        included = {item["asset_revision"]: item for item in selected["references"] if item["included"]}
        definitions = {item["id"]: item for item in binding.manifest["assets"]}
        gen = shot["generation"]
        if gen["mode"] != SPEC["mode"]:
            self.assertEqual(gen["mode"], "text_to_video")
            self.assertEqual(gen["reference_asset_ids"], [])
            self.assertFalse(included)
            return None

        inputs, pins = [], []
        self.assertTrue(0 < len(gen["reference_asset_ids"]) <= SPEC["maximum_reference_images"])
        for alias in gen["reference_asset_ids"]:
            saved = definitions[alias]
            self.assertEqual(saved["kind"], "image")
            asset = self.reopened.assets.get(saved["revision_id"])
            approval = included.pop(asset.revision_id)
            self.assertEqual(approval["asset_sha256"], saved["sha256"])
            self.assertEqual(asset.sha256, saved["sha256"])
            self.assertEqual(asset.kind, "image")
            self.assertTrue(0 < asset.size_bytes <= MAX_REFERENCE_BYTES)
            with self.reopened.assets.path(asset, verify=True).open("rb") as media:
                raw = media.read(asset.size_bytes + 1)
            self.assertEqual(len(raw), asset.size_bytes)
            self.assertEqual(sha256(raw).hexdigest(), saved["sha256"])
            pins.append((asset.revision_id, approval["approval_revision"]))
            inputs.append({"type": "image", "data": base64.b64encode(raw).decode("ascii"),
                           "mime_type": SPEC["mime_type"]})
        self.assertFalse(included)
        inputs.append({"type": "text", "text": shot["prompt"]})
        return canonical({"model": SPEC["model"], "input": inputs}), pins

    def assert_no_dispatch(self):
        with self.reopened.store.tx(False) as cx:
            tables = {row[0] for row in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ("v3_runs", "v3_attempts", "v3_spend_reservations", "budget_records"):
                self.assertIn(table, tables)
                self.assertEqual(cx.execute("SELECT count(*) FROM " + table).fetchone()[0], 0, table)
            for table in ("v3_provider_attempts", "v3_provider_events"):
                if table in tables:
                    self.assertEqual(cx.execute("SELECT count(*) FROM " + table).fetchone()[0], 0, table)
        self.no_socket.assert_not_called()

    def test_saved_selection_round_trips_as_ordered_inline_pngs_without_becoming_executable(self):
        capability = snapshot()
        limit = capability["modes"][SPEC["mode"]]
        self.assertEqual(capability["model"], SPEC["model"])
        self.assertEqual(limit["character_image_limits"], SPEC["character_image_limits"])
        self.assertEqual(limit["reference_images_max"], SPEC["maximum_reference_images"])
        self.assertIs(limit["offline_adapter"], False)
        self.assertIs(limit["dispatch_authorized"], SPEC["conditioning_dispatch_authorized"])

        saved = self.reopened.revalidate(self.bound.asset.revision_id)
        self.assertEqual(saved.document_json, self.bound.document_json)
        self.assertIs(saved.document["conditioning_executable"], False)
        self.assertIs(saved.document["dispatch_authorized"], False)

        for shot in selector.story()["shots"]:
            shot_id = shot["id"]
            with self.subTest(shot=shot_id):
                names = SPEC["relevant_reference_names"][shot_id]
                projection = self.fixture_inputs(saved, shot_id)
                if not names:
                    self.assertIsNone(projection, "Text shots never receive an image part.")
                    continue
                raw, pins = projection
                self.assertEqual(pins, [(self.media[name].revision_id, self.approvals[name].revision_id) for name in names])
                document = json.loads(raw)
                self.assertEqual(set(document), {"model", "input"})
                self.assertEqual(document["model"], SPEC["model"])
                *images, text = document["input"]
                self.assertEqual(text, {"type": "text", "text": shot["prompt"]})
                for part, name in zip(images, names, strict=True):
                    decoded = base64.b64decode(part["data"], validate=True)
                    self.assertEqual(set(part), {"type", "data", "mime_type"})
                    self.assertEqual((part["type"], part["mime_type"]), ("image", "image/png"))
                    expected = self.media[name]
                    self.assertEqual(decoded, self.assets.path(expected, verify=True).read_bytes())
                    self.assertEqual(sha256(decoded).hexdigest(), expected.sha256)

        # The real release seams still refuse this shot. No fallback to
        # text, workflow run, credentials, prepared request, or reserve.
        identity = ProviderIdentity(self.scope, "fixture-run", "fixture-execution", "video:shot_3",
                                    "fixture-attempt", "fixture-key-version", "fixture-provider-account")
        self.assertCode(SPEC["expected_service_hold"], lambda: self.reopened.prepare_provider_request(
            self.bound.asset.revision_id, shot_id="shot_3", identity=identity))
        compiled = compile_execution(canonical(saved.manifest), capabilities=documented_profiles(), scope=self.scope)
        self.assertFalse(compiled.valid)
        self.assertIsNone(compiled.revision)
        self.assertEqual({issue.code for issue in compiled.issues}, {SPEC["expected_compiler_hold"]})
        shot = next(shot for shot in saved.manifest["shots"] if shot["id"] == "shot_3")
        with self.assertRaises(AdapterError) as held:
            prepare_omni_request({"mode": SPEC["mode"], "prompt": shot["prompt"],
                                 "duration_seconds": shot["generation"]["duration_frames"] // 30,
                                 "width": 720, "height": 1280}, identity=identity)
        self.assertEqual(held.exception.code, SPEC["expected_adapter_hold"])
        self.assert_no_dispatch()

    def test_withdrawn_selected_image_blocks_a_fresh_projection(self):
        def project_current():
            binding = self.reopened.revalidate(self.bound.asset.revision_id)
            return self.fixture_inputs(binding, "shot_3")

        _, pins = project_current()
        approval = self.approvals["alice_and_cup"]
        self.assertIn((self.media["alice_and_cup"].revision_id, approval.revision_id), pins)
        self.service.withdraw_reference(approval.revision_id, principal=self.principal,
                                        statement="The synthetic reference approval is withdrawn.")
        original = self.assets.path(self.bound.asset, verify=True).read_bytes()
        self.assertCode(SPEC["expected_withdrawn_hold"], project_current)
        self.assertEqual(self.assets.path(self.bound.asset, verify=True).read_bytes(), original)
        self.assert_no_dispatch()

from contextlib import contextmanager
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.workspaces import Workspaces
from cutline.v3.api import APIError, API_VERSION, V3API, read_json
from cutline.v3.execution import TrustedScope

FIXTURES = Path(__file__).parent / "fixtures" / "v3_manifest"


class RecordedAdmission:
    """Service-boundary fixture; actual shared-index races have separate tests."""
    def __init__(self):
        self.confirmed = []

    @contextmanager
    def __call__(self, request_id, digest, **kwargs):
        parent = self
        class Ticket:
            def confirm(self, **result):
                parent.confirmed.append((request_id, digest, kwargs, result))
        yield Ticket()


class V3APITests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name)/"account")
        self.catalog = Workspaces(self.store)
        self.scope = TrustedScope("owner", "default")
        self.admission = RecordedAdmission()
        self.api = V3API(self.store, self.scope, enabled=True, admission=self.admission)
        self.manifest = json.loads((FIXTURES/"2_shots.json").read_text())

    def preview(self, **updates):
        data = {"api_version": API_VERSION, "mode": "offline", "manifest": self.manifest}
        data.update(updates)
        return self.api.preview(data)

    def admit(self, plan, request="request-1"):
        return self.api.admit({"api_version": API_VERSION, "plan_id": plan["plan_id"],
                               "request_id": request, "confirmed_offline": True})

    def test_explicit_feature_and_mode_gates_never_substitute_a_demo(self):
        with self.assertRaises(APIError) as error:
            V3API(self.store, self.scope)
        self.assertEqual(error.exception.code, "V3_DISABLED")
        with self.assertRaises(APIError) as error:
            self.preview(mode="live")
        self.assertEqual(error.exception.code, "LIVE_EXECUTION_DISABLED")
        self.assertEqual(self.api.store.list_runs(), [])

    def test_profile_scope_and_measurement_authority_cannot_be_supplied(self):
        for field in ("capabilities", "scope", "credential", "executable", "measured_assets"):
            with self.subTest(field=field), self.assertRaises(APIError) as error:
                self.preview(**{field: {"approved": True}})
            self.assertEqual(error.exception.code, "REQUEST_FIELDS")
        changed = copy.deepcopy(self.manifest)
        changed["shots"][0]["generation"]["capability_id"] = "client-free-live-model"
        with self.assertRaises(APIError) as error:
            self.preview(manifest=changed)
        self.assertEqual(error.exception.code, "INVALID_PLAN")

    def test_preview_is_not_admission_and_summaries_are_variable(self):
        first = self.preview()
        other = self.preview(manifest=json.loads((FIXTURES/"7_shots.json").read_text()))
        self.assertEqual((first["summary"]["shots"], other["summary"]["shots"]), (2, 7))
        self.assertEqual(self.api.store.list_runs(), [])
        self.assertFalse(first["provider_dispatch_authorized"])
        self.assertFalse(first["production_qualified"])
        self.assertEqual(first["cost"]["provider_calls"], 0)
        self.assertFalse(first["video_output_estimate"]["complete"])

    def test_admission_requires_shared_authority_and_confirmation(self):
        plan = self.preview()
        with self.assertRaises(APIError) as error:
            self.api.admit({"api_version": API_VERSION, "plan_id": plan["plan_id"],
                            "request_id": "x", "confirmed_offline": False})
        self.assertEqual(error.exception.code, "OFFLINE_CONSENT")
        self.api.admission = None
        with self.assertRaises(APIError) as error:
            self.admit(plan)
        self.assertEqual(error.exception.code, "ADMISSION_UNAVAILABLE")
        self.assertEqual(self.api.store.list_runs(), [])

    def test_lost_ack_replays_same_revision_even_after_preview_expiry(self):
        plan = self.preview()
        first = self.admit(plan)
        with patch("cutline.v3.api.time.time", return_value=plan["expires_at"]+1):
            second = self.admit(plan)
            with self.assertRaises(APIError) as error:
                self.admit(plan, "request-new")
        self.assertEqual(error.exception.code, "PLAN_EXPIRED")
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["replayed"])
        self.assertEqual(len(self.api.store.list_runs()), 1)
        self.assertEqual(len(self.admission.confirmed), 1)
        self.assertEqual(self.admission.confirmed[0][3], {"run_id": first["id"], "active": True})

    def test_changed_plan_under_same_request_is_explicit_conflict(self):
        first = self.admit(self.preview())
        changed = copy.deepcopy(self.manifest)
        changed["shots"][0]["purpose"] = "A different edit requirement"
        second_plan = self.preview(manifest=changed)
        with self.assertRaises(APIError) as error:
            self.admit(second_plan)
        self.assertEqual(error.exception.code, "SUBMISSION_CONFLICT")
        self.assertEqual(self.api.store.list_runs()[0]["id"], first["id"])

    def test_versioned_runs_do_not_enter_the_legacy_worker_queue(self):
        created = self.admit(self.preview())
        view = self.api.get("/api/v3/runs/"+created["id"])
        self.assertEqual(view["api_version"], API_VERSION)
        self.assertEqual(len(view["storyboard"]), 2)
        self.assertEqual(view["exports"], [])
        self.assertEqual(self.store.list(), [])
        text = json.dumps(view)
        for private in (str(self.store.root), "provider_key_version", "receipt", "relative_path"):
            self.assertNotIn(private, text)

    def test_cross_workspace_plan_run_and_artifact_are_unavailable(self):
        plan = self.preview()
        created = self.admit(plan)
        work = self.catalog.create("Another workspace")
        other = V3API(self.catalog.store(work), TrustedScope("owner", work), enabled=True,
                      admission=RecordedAdmission())
        with self.assertRaises(APIError) as error:
            other.admit({"api_version": API_VERSION, "plan_id": plan["plan_id"],
                         "request_id": "request-1", "confirmed_offline": True})
        self.assertEqual(error.exception.code, "PLAN_UNAVAILABLE")
        with self.assertRaises(APIError):
            other.run(created["id"])
        with self.assertRaises(APIError):
            other.artifact(created["id"], "asset_"+"a"*32)
        with self.assertRaises(Conflict):
            V3API(self.store, TrustedScope("intruder", "default"), enabled=True)

    def test_unknown_asset_binding_rejected_before_plan_is_saved(self):
        with self.assertRaises(Conflict):
            self.preview(asset_bindings={"shot_0": "asset_"+"a"*32})
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_api_plans").fetchone()[0], 0)

    def test_cancel_is_authoritative_and_never_marks_an_export_ready(self):
        created = self.admit(self.preview())
        status, value = self.api.post("/api/v3/runs/"+created["id"]+"/cancel", {"api_version": API_VERSION})
        self.assertEqual(status, 200)
        self.assertTrue(value["cancel_requested"])
        self.assertEqual(value["exports"], [])


class V3JSONTests(unittest.TestCase):
    def test_reject_duplicate_keys_deep_oversize_nonfinite_and_invalid_unicode(self):
        for value in (b'{"a":1,"a":2}', b'{"x":NaN}', b'{"x":1e9999}',
                      b'{"x":"\\ud800"}', b'{"x":"\xff"}', b'[]', b'x'*262145,
                      b'{"x":'+b'['*40+b'0'+b']'*40+b'}'):
            with self.subTest(value=value[:30]), self.assertRaises(APIError):
                read_json(value)

    def test_valid_large_v3_body_can_exceed_legacy_five_kilobytes(self):
        value = {"api_version": API_VERSION, "text": "a"*8000}
        self.assertEqual(read_json(json.dumps(value).encode()), value)


if __name__ == "__main__":
    unittest.main()

"""Disposable WSGI adapter only. The candidate isn't installed in the production dispatcher."""
from contextlib import contextmanager
from unittest.mock import patch
import unittest

from cutline.v3.api import API_VERSION, V3API
from cutline.v3.duration_assessment import PATH, SavedDurationAssessment
from cutline.v3.duration_intent import VERSION
from cutline.v3.execution import TrustedScope
from cutline.v3 import integration
import test_v3_routes as routes
from test_v3_duration_intent_integration import snapshot


class SavedDurationWSGI(unittest.TestCase):
    setUp = routes.V3Routes.setUp
    call = routes.V3Routes.call
    plan = routes.V3Routes.plan

    def body(self, plan_id, minimum=930):
        return {"api_version": API_VERSION, "plan_id": plan_id,
                "duration_intent": {"schema_version": VERSION, "minimum_frames": minimum, "preferred_frames": 600}}

    @contextmanager
    def inject(self, enabled=True):
        # Existing Studio.__call__ authenticates, selects workspace and checks CSRF;
        # replace ONLY the request-scoped service in this fixture, never global route registration.
        def resolver(studio, member, workspace_id, store):
            return SavedDurationAssessment(store.db, TrustedScope(member or "owner", workspace_id),
                                           enabled=enabled and studio.v3_offline_enabled)
        with patch.object(integration, "api_for", side_effect=resolver), patch.object(
                V3API, "__init__", side_effect=AssertionError("assessor must not initialize the V3 database")):
            yield

    def test_success_is_planned_not_measured_and_never_changes_saved_plan_or_queue(self):
        pid = self.plan()["plan_id"]
        before = snapshot(self.root)
        with self.inject():
            for minimum, missing in ((1350, 630), (720, 0), (719, 0), (None, None), (1830, 1110)):
                status, headers, result = self.call(PATH, data=self.body(pid, minimum))
                self.assertEqual(status, 200, result)
                self.assertEqual(result, {"api_version": API_VERSION, "duration_source": "saved_plan",
                    "planned_frames": 720, "fps": 30, "shortfall_frames": missing, "measured": False,
                    "provider_dispatch_authorized": False,
                    "notice": "Planned visual duration only. No export was measured and no generation was authorized."})
                self.assertEqual(headers["X-Cutline-Review-Scope"], "owner/default")
        self.assertEqual(snapshot(self.root), before)

    def test_absent_denied_and_invalid_are_read_only_on_empty_workspace(self):
        data = self.body("plan_"+"f"*32)
        before = snapshot(self.root)
        cases = [({"data": data}, 404), ({"data": {**data, "planned_frames": 900}}, 400),
                 ({"data": data, "headers": {"HTTP_AUTHORIZATION": ""}}, 401),
                 ({"data": data, "headers": {"HTTP_X_CUTLINE_INTENT": ""}}, 403),
                 ({"data": data, "headers": {"HTTP_ORIGIN": "http://other.invalid"}}, 403),
                 ({"data": data, "scope": "other"}, 409),
                 ({"raw": b'{"api_version":"a","api_version":"b"}'}, 400)]
        with self.inject():
            for args, expected in cases:
                status, _, message = self.call(PATH, **args)
                self.assertEqual(status, expected, message)
                self.assertEqual(snapshot(self.root), before)

    def test_off_by_default_and_no_file_created_for_absent_db(self):
        path = self.root.root/"never-created.sqlite3"
        scope = TrustedScope("owner", "default")
        data = self.body("plan_"+"f"*32)
        for service, expected in ((SavedDurationAssessment(path, scope), "NOT_FOUND"),
                                  (SavedDurationAssessment(path, scope, enabled=True), "PLAN_UNAVAILABLE")):
            from cutline.v3.api import APIError
            with self.assertRaises(APIError) as error:
                service.post(PATH, data)
            self.assertEqual(error.exception.code, expected)
            self.assertFalse(path.exists())
        before = snapshot(self.root)
        with self.inject(False):
            self.assertEqual(self.call(PATH, data=data)[2]["code"], "NOT_FOUND")
        self.assertEqual(snapshot(self.root), before)

    def test_tamper_expiry_and_ambiguous_archive_rejected_without_changes(self):
        plan = self.plan()
        with self.root.tx() as cx:
            original = cx.execute("SELECT * FROM v3_api_plans WHERE id=?", (plan["plan_id"],)).fetchone()
            cases = [("1", original["document"], "0"*64, original["expires"], "PLAN_INTEGRITY"),
                     ("2", original["document"], original["revision_digest"], 0, "PLAN_EXPIRED"),
                     ("3", '{"mode":"offline",'+original["document"][1:], original["revision_digest"],
                      original["expires"], "PLAN_INTEGRITY")]
            for tag, doc, digest, expires, code in cases:
                cx.execute("INSERT INTO v3_api_plans VALUES(?,?,?,?,?,?,?)", ("plan_"+tag*32, original["scope"],
                           original["registry_revision"], digest, doc, original["created"], expires))
        before = snapshot(self.root)
        with self.inject():
            for tag, _, _, _, expected in cases:
                status, _, result = self.call(PATH, data=self.body("plan_"+tag*32))
                self.assertEqual((status, result["code"]), (409, expected))
        self.assertEqual(snapshot(self.root), before)

    def test_one_members_plan_is_unavailable_to_another_warmed_account(self):
        # Use real HTTP/auth/scope checks with local verified identities, not a live Google login.
        members = ("a"*32, "b"*32)
        self.studio.accounts.public_signup = True
        self.studio.accounts.origin = "http://localhost"
        self.studio.accounts.authenticated = lambda cookie: False
        self.studio.accounts.member = lambda cookie: cookie if cookie in members else None
        self.studio.accounts.members = lambda: members
        self.auth = ""
        stores = [self.studio.tenants.workspaces(m).store("default") for m in members]
        for store in stores:
            store.save_workspace({"name": "Test", "brief": "Explain motion", "voice": "Kore", "cap": 550})
        def opts(i):
            return {"cookie": members[i], "scope": members[i]+"/default", "headers": {"HTTP_ORIGIN":"http://localhost"}}
        plan = self.plan(**opts(0))
        before = [snapshot(s) for s in [self.root, *stores]]
        with self.inject():
            self.assertEqual(self.call(PATH, data=self.body(plan["plan_id"]), **opts(0))[0], 200)
            self.assertEqual(self.call(PATH, data=self.body(plan["plan_id"]), **opts(1))[2]["code"], "PLAN_UNAVAILABLE")
        self.assertEqual([snapshot(s) for s in [self.root, *stores]], before)

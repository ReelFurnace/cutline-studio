"""Independent account-scope check for the new inspector shell and source link."""
import unittest
from urllib.parse import urlencode

from cutline.v3.api import API_VERSION
import test_frontend_assets as assets


class InspectorScopeReviewTests(unittest.TestCase):
    def test_same_workspace_name_does_not_rebind_another_accounts_saved_plan(self):
        case = assets.InspectorWSGITests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        fixture = case.fixture
        members = ("a" * 32, "b" * 32)
        app = fixture.studio
        app.accounts.public_signup = True
        app.accounts.origin = "http://localhost"
        app.accounts.authenticated = lambda cookie: False
        app.accounts.member = lambda cookie: cookie if cookie in members else None
        app.accounts.members = lambda: members
        app.tenants.members = app.accounts.members
        for member in members:
            app.tenants.workspaces(member).store("default").save_workspace({
                "name": "Same visible workspace", "brief": "Private planning", "voice": "Kore", "cap": 550})
        fixture.auth = ""
        fixture.cookie, fixture.scope = members[0], members[0] + "/default"
        origin = {"HTTP_ORIGIN": "http://localhost"}
        code, _, context = fixture.call("/api/v3/director/contexts", headers=origin, data={
            "api_version": API_VERSION, "request_id": "review-private-context", "sources": fixture.sources})
        self.assertEqual(code, 201)
        code, _, job = fixture.call("/api/v3/director/jobs", headers=origin, data={
            "api_version": API_VERSION, **fixture.payload(context=context, request="review-private-job")})
        self.assertEqual(code, 201)
        route = "/plan-inspector/" + job["job_id"]
        pin = urlencode({"workspace_scope": fixture.scope, "review_scope": fixture.scope})
        code, headers, body = case.request(route, authenticated=False, query=pin,
                                            headers={"HTTP_COOKIE": members[0]})
        self.assertEqual(code, 200)
        self.assertIn(('name="inspector-account" content="' + members[0] + '"').encode(), body)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        code, _, body = case.request(route, authenticated=False, query=pin,
                                     headers={"HTTP_COOKIE": members[1]})
        self.assertEqual(code, 409)
        self.assertNotIn(members[0].encode(), body)
        code, _, body = case.request("/plan-inspector", authenticated=False,
                                     headers={"HTTP_COOKIE": members[1]})
        self.assertEqual(code, 200)
        self.assertIn(('name="inspector-account" content="' + members[1] + '"').encode(), body)
        self.assertNotIn(members[0].encode(), body)
        fixture.cookie, fixture.scope = members[1], members[1] + "/default"
        code, _, value = fixture.call("/api/v3/director/jobs/" + job["job_id"] + "/review")
        self.assertEqual(code, 404)
        self.assertNotIn(fixture.sources[0]["text"], str(value))
        for member in members:
            with app.tenants.workspaces(member).store("default").tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

"""Actual authenticated WSGI + durable ReviewService; DOM tests use IPC, no browser/network.

The local MP4s are test media. Synthetic ratings below are software fixtures,
never claims of human viewing, production quality or production qualification.
"""
import base64
from contextlib import suppress
import fcntl
from io import BytesIO
import json
import os
from pathlib import Path
import selectors
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
import test_v3_review_service as media_fixtures


@unittest.skipUnless(all(shutil.which(t) for t in ("node", "ffmpeg", "ffprobe", "prlimit")), "Node and local media tools required")
class HumanReviewUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        media_fixtures.ReviewServiceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls.template.cleanup()

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0"}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        blocked = patch("socket.socket", side_effect=AssertionError("Review UI tests cannot use the network"))
        blocked.start()
        self.addCleanup(blocked.stop)
        source, self.run_id = self.fixtures[True]
        directory = Path(self.temp.name) / "studio"
        shutil.copytree(source, directory)
        self.store = Store(directory, require_existing=True)
        self.studio = Studio(self.store, "review-ui-fixture")
        self.auth = "Basic " + base64.b64encode(b"owner:review-ui-fixture").decode()
        self.cookie = ""
        self.api = "/api/v3/runs/" + self.run_id

    def call(self, path, *, method="GET", body=None, headers=None, authenticated=True):
        parsed = urlsplit(path)
        raw = body.encode() if isinstance(body, str) else json.dumps(body or {}).encode()
        e = {"PATH_INFO": parsed.path, "QUERY_STRING": parsed.query, "REQUEST_METHOD": method,
            "HTTP_AUTHORIZATION": self.auth if authenticated else "", "HTTP_COOKIE": self.cookie,
            "HTTP_HOST": "localhost", "wsgi.url_scheme": "http", "CONTENT_TYPE": "application/json",
            "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw),
            "HTTP_X_CUTLINE_WORKSPACE": "default", "HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default",
            "HTTP_X_CUTLINE_INTENT": "studio"}
        for key, value in (headers or {}).items():
            name = key.upper().replace("-", "_")
            e[name if name in ("CONTENT_TYPE", "CONTENT_LENGTH") else "HTTP_" + name] = value
        meta = []
        output = b"".join(self.studio(e, lambda status, fields: meta.extend([int(status.split()[0]), dict(fields)])))
        return {"status": meta[0], "headers": meta[1], "body": output.decode(errors="replace")}

    def post(self, path, payload):
        result = self.call(path, method="POST", body={"api_version": API_VERSION, **payload})
        self.assertIn(result["status"], (200, 201), result)
        return json.loads(result["body"])

    def test_unrecognised_success_response_cannot_enable_actions(self):
        for scenario in ("future_envelope", "absent_envelope"):
            with self.subTest(scenario=scenario):
                self.assertFalse(any(r.get("method") == "POST" for r in self.dom(scenario)))

    def test_cost_read_checks_identity_and_never_mutates(self):
        requests = self.dom("costs")
        self.assertTrue(all(r["method"] == "GET" for r in requests))
        endpoint = self.api + "/cost-projection"
        self.assertEqual(self.call(endpoint, authenticated=False)["status"], 401)
        for override in ({"X-Cutline-Review-Scope": "another/default"}, {"X-Cutline-Workspace": "another"}):
            self.assertEqual(self.call(endpoint, headers=override)["status"], 409)
        detail = self.call("/reviews/" + self.run_id)
        self.assertIn("Check saved costs", detail["body"])
        self.assertNotIn("Authorize purchase", detail["body"])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)

    def test_hold_preview_uses_the_same_read_and_clears_on_lost_scope(self):
        import test_v3_spending_preview as preview
        from test_v3_plan_admission import example

        plan = self.post("/api/v3/plans", {"mode": "offline", "manifest": example()})
        self.run_id = self.post("/api/v3/runs", {
            "plan_id": plan["plan_id"], "request_id": "hold-demo", "confirmed_offline": True})["id"]
        service, offer = preview.synthetic_plan(self.store, self.run_id)
        self.assertTrue(service.fixture_worker(offer, handlers={"audio": preview.accepted}).tick(self.run_id))
        # The existing review history read installs its own journal on first access.
        self.assertEqual(self.call(f"/api/v3/runs/{self.run_id}/reviews")["status"], 200)
        before = preview.snapshot(self.store)
        self.assertTrue(all(r["method"] == "GET" for r in self.dom("fixture_holds")))
        self.assertEqual(before, preview.snapshot(self.store))

    def test_unsupported_plan_keeps_the_historical_totals_without_a_forecast(self):
        from dataclasses import replace
        import test_v3_spending_preview as preview
        from test_v3_plan_admission import example
        from cutline.v3.execution import TrustedScope
        from cutline.v3.plan_admission import COMPARISON_FIXTURE, PlanAdmission
        from cutline.v3.store import V3Store

        plan = self.post("/api/v3/plans", {"mode": "offline", "manifest": example()})
        self.run_id = self.post("/api/v3/runs", {
            "plan_id": plan["plan_id"], "request_id": "other-pin", "confirmed_offline": True})["id"]
        schedule = replace(COMPARISON_FIXTURE, credential_version="synthetic-other")
        service = PlanAdmission(V3Store(self.store, TrustedScope("owner", "default")), schedule,
                                read_schedule=lambda: schedule)
        offer = service.preview(self.run_id, run_cap_cents=454)
        service.reserve(offer, approved_digest=offer.fingerprint, approved_cents=454)
        endpoint = f"/api/v3/runs/{self.run_id}"
        self.assertIsNone(json.loads(self.call(endpoint + "/cost-projection")["body"])["fixture_holds"])
        self.assertEqual(self.call(endpoint + "/reviews")["status"], 200)
        before = preview.snapshot(self.store)
        self.assertTrue(all(r["method"] == "GET" for r in self.dom("unavailable_holds")))
        self.assertEqual(before, preview.snapshot(self.store))

    def test_held_run_shows_saved_reason_named_steps_and_audio(self):
        with self.store.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='hold',public_error=? WHERE id=?",
                       ("Saved audio needs attention", self.run_id))
            cx.execute("UPDATE v3_nodes SET state='failed',reason=? WHERE run_id=? AND node_id='render:video'",
                       ("Missing local inputs", self.run_id))
        self.dom("held_details")

    def test_authenticated_gated_page_and_escaped_server_scope(self):
        for path in ("/reviews", "/reviews/" + self.run_id):
            self.assertEqual(self.call(path, authenticated=False)["status"], 401)
            result = self.call(path)
            self.assertEqual(result["status"], 200)
            self.assertEqual(result["headers"]["Cache-Control"], "private, no-store")
            self.assertIn('name="review-account" content="owner"', result["body"])
            self.assertNotIn("<!-- review-context -->", result["body"])
        settings = self.store.workspace()
        settings["name"] = 'Review <script>"&'
        self.store.save_workspace(settings)
        page = self.call("/reviews")["body"]
        self.assertIn("Review &lt;script&gt;&quot;&amp;", page)
        self.assertNotIn('Review <script>"&', page)
        self.assertIn('href="/reviews"', self.call("/runs")["body"])
        self.studio.v3_review_ui_enabled = False
        self.assertEqual(self.call("/reviews")["status"], 404)
        self.assertEqual(self.call("/reviews/" + self.run_id)["status"], 404)
        self.assertNotIn("Review saved videos", self.call("/runs")["body"])
        # Existing V3 API behavior does not depend on the new UI flag.
        self.assertEqual(self.call(self.api)["status"], 200)
        with patch.dict(os.environ, {"CUTLINE_V3_OFFLINE": "0", "CUTLINE_V3_REVIEW_UI": "1"}):
            disabled = Studio(self.store, "review-ui-fixture")
        self.assertFalse(disabled.v3_review_ui_enabled)
        self.studio = disabled
        self.assertEqual(self.call(self.api)["status"], 404)

    def test_scope_pins_compare_authenticated_scope_without_selecting_it(self):
        original = json.loads(self.call(self.api)["body"])
        path = original["exports"][0]["url"]
        urls = ["/reviews", "/reviews/" + self.run_id, self.api, self.api + "/cost-projection", path]
        for url in urls:
            for query in ("workspace_scope=other", "review_scope=another%2Fdefault",
                          "workspace_scope=default&workspace_scope=default", "review_scope="):
                with self.subTest(url=url, query=query):
                    result = self.call(url + "?" + query)
                    self.assertEqual(result["status"], 409, result)
                    self.assertEqual(json.loads(result["body"])["code"], "WORKSPACE_CHANGED")
                    self.assertNotIn(self.run_id, result["body"])
        for header in ({"X-Cutline-Review-Scope": "another/default"}, {"X-Cutline-Workspace": "another"}):
            result = self.call(self.api + "/review-sessions", method="POST", headers=header,
                               body={"api_version": API_VERSION, "request_id": "wrong-scope"})
            self.assertEqual(result["status"], 409, result)
            self.assertEqual(json.loads(result["body"])["code"], "WORKSPACE_CHANGED")
        self.assertEqual(json.loads(self.call(self.api + "/reviews")["body"])["sessions"], [])
        self.assertEqual(json.loads(self.call(self.api)["body"])["id"], original["id"])

    def test_actual_video_captions_and_evidence_stay_authenticated_private_and_pinned(self):
        run = json.loads(self.call(self.api)["body"])
        self.assertEqual(len(run["exports"]), 3)
        for export in run["exports"]:
            path = export["url"] + "?" + urlencode({"workspace_scope": "default", "review_scope": "owner/default"})
            self.assertEqual(self.call(path, authenticated=False)["status"], 401)
            head = self.call(path, method="HEAD")
            self.assertEqual(head["status"], 200)
            self.assertEqual(head["body"], "")
            self.assertEqual(head["headers"]["Cache-Control"], "private, no-store")
            self.assertEqual(head["headers"]["X-Cutline-Review-Scope"], "owner/default")
            result = self.call(path, headers={"Range": "bytes=0-3"})
            self.assertEqual(result["status"], 206)
            self.assertEqual(result["headers"]["Content-Length"], "4")
            self.assertEqual(result["headers"]["Cache-Control"], "private, no-store")
            self.assertNotIn(str(self.store.root), result["body"])
            if export["label"] == "Captions":
                self.assertTrue(self.call(path)["body"].startswith("WEBVTT"))
            if export["label"] == "Technical evidence":
                self.assertIsInstance(json.loads(self.call(path)["body"]), dict)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_scope_query_is_bounded_and_session_link_is_not_free_form(self):
        for query in ("&".join("x=" + str(i) for i in range(6)), "session=outside", "session=&session="):
            self.assertEqual(self.call("/reviews/" + self.run_id + "?" + query)["status"], 400)

    def dom(self, scenario):
        # Requests travel via JSON lines over pipes to the real WSGI app. No
        # socket, browser, profile, credentials from user sessions or HTTP server.
        child = subprocess.Popen(["node", "tests/review-ui.cjs", scenario, self.run_id],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, bufsize=1)
        requests = []
        timer = time.monotonic() + 35
        selector = selectors.DefaultSelector()
        selector.register(child.stdout, selectors.EVENT_READ)
        buffered = b""
        try:
            while child.poll() is None:
                remaining = timer - time.monotonic()
                if remaining <= 0:
                    self.fail("DOM/API test exceeded its bounded execution time")
                if b"\n" not in buffered:
                    if not selector.select(min(remaining, 1)):
                        continue
                    chunk = os.read(child.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    buffered += chunk
                    if b"\n" not in buffered:
                        continue
                line, buffered = buffered.split(b"\n", 1)
                message = json.loads(line)
                if "control" in message:
                    if message["control"] == "switch_workspace":
                        new_id = self.studio.workspaces.create("Another review workspace")
                        self.cookie = "reelfurnace-workspace=" + new_id
                    elif message["control"] == "expire_session":
                        # Advance only the service clock, without changing stored history.
                        future = time.time() + 7200
                        self.clock = patch("cutline.v3.api.ReviewService", side_effect=lambda store:
                            media_fixtures.ReviewService(store, clock=lambda: future))
                        self.clock.start()
                        self.addCleanup(self.clock.stop)
                    elif message["control"] == "hold_release":
                        lock_path = Path(self.temp.name) / "release.lock"
                        self.release = lock_path.open("w")
                        self.addCleanup(self.release.close)
                        fcntl.flock(self.release, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        self.studio.release_lock = str(lock_path)
                    elif message["control"] == "release_resume":
                        fcntl.flock(self.release, fcntl.LOCK_UN)
                    else:
                        self.fail("Unknown fixture control")
                    response = {"status": 200, "headers": {}, "body": "{}"}
                else:
                    requests.append(message)
                    response = self.call(message["path"], method=message.get("method", "GET"),
                                         body=message.get("body"), headers=message.get("headers"))
                try:
                    child.stdin.write(json.dumps({"id": message["id"], **response}) + "\n")
                    child.stdin.flush()
                except BrokenPipeError:
                    break
            code = child.wait(timeout=3)
            stderr = child.stderr.read()
            self.assertEqual(code, 0, stderr)
            self.assertIn("PASS", stderr)
        finally:
            selector.close()
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
            with suppress(BrokenPipeError):
                child.stdin.close()
            child.stdout.close(); child.stderr.close()
        return requests

    def test_dom_manual_evidence_ratings_keyboard_cancel_and_immutable_history(self):
        requests = self.dom("complete")
        mutations = [r for r in requests if r.get("method") == "POST"]
        self.assertEqual(len(mutations), 5)  # one session, three observations, one review
        history = json.loads(self.call(self.api + "/reviews")["body"])
        self.assertEqual(len(history["sessions"]), 1)
        self.assertIsNotNone(history["sessions"][0]["review_id"])
        self.assertEqual(history["sessions"][0]["recorded_creative_status"], "inconclusive")

    def test_dom_lost_ack_exact_retry_survives_reload_and_changed_fields(self):
        requests = self.dom("lost_ack")
        writes = [r for r in requests if r.get("method") == "POST"]
        self.assertEqual(len(writes), 3)
        self.assertEqual(writes[-2]["body"], writes[-1]["body"])
        session = json.loads(self.call(self.api + "/reviews")["body"])["sessions"][0]
        view = json.loads(self.call(self.api + "/review-sessions/" + session["session_id"])["body"])
        self.assertEqual(len(view["evidence"]), 1)
        self.assertEqual(view["evidence"][0]["note"], "Software test observation: original exact text.")

    def test_dom_scope_change_unloads_media_and_stale_response_cannot_restore_it(self):
        requests = self.dom("scope")
        self.assertEqual(sum(r.get("method") == "POST" for r in requests), 1)

    def test_dom_lost_submission_ack_requires_exact_manual_replay_even_when_history_exists(self):
        requests = self.dom("lost_review_ack")
        writes = [r for r in requests if r.get("method") == "POST"]
        self.assertEqual(len(writes), 3)
        self.assertEqual(writes[-2]["body"], writes[-1]["body"])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_decisions").fetchone()[0], 1)

    def test_dom_actual_release_fence_refusal_preserves_request_and_retries_once(self):
        requests = self.dom("release")
        writes = [r for r in requests if r.get("method") == "POST"]
        self.assertEqual(len(writes), 3)
        self.assertEqual(writes[-2]["body"], writes[-1]["body"])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_evidence").fetchone()[0], 1)

    def test_dom_failed_refresh_and_storage_failure_preserve_notes_without_writes(self):
        self.dom("failure")

    def test_dom_expired_session_keeps_notes_and_requires_new_attestations(self):
        self.dom("expired")


if __name__ == "__main__":
    unittest.main()

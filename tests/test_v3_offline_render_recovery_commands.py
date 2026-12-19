"""Hosted-only real admitted local Render holds and command custody."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import multiprocessing
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline.admission import Ticket
from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import TrustedScope, canonical, digest_json
from cutline.v3.integration import WorkspaceWorker, api_for
from cutline.v3.media_probe import ToolRunner
from cutline.v3.offline_recovery_commands import ACTION, BINDING_EVENT, INTENT, TABLE, OfflineRenderRecovery
from cutline.v3.render import offline_handlers
from cutline.v3.store import MAX_LOCAL_ATTEMPTS, V3Store
from cutline.v3.worker import Worker
from tools.v3_render_fixture import SCRIPT, fixture_manifest
import test_v3_routes as fixtures


def _recovery_process(root, path, command, phase, report, release):
    """Spawn-safe target using a new Studio on the same disposable SQLite files."""
    with report, release, ExitStack() as stack:
        stack.enter_context(patch("socket.socket", side_effect=AssertionError("Offline child only")))
        store = Store(root, require_existing=True)
        studio = Studio(store, "local-fixture-password")
        caller = SimpleNamespace(studio=studio, auth=studio.credential)

        def park(label, run_id):
            report.send((label, run_id))
            # Parent must terminate this child. A graceful unpark is not a
            # crash substitute and cannot qualify the witness.
            release.recv()
            raise AssertionError("Crash-boundary child was not killed")

        if phase == "before-commit":
            actual_update = V3Store._queue_local_resume

            def park_uncommitted(graph, cx, run_id):
                actual_update(graph, cx, run_id)
                park("workspace-write-uncommitted", run_id)

            stack.enter_context(patch.object(V3Store, "_queue_local_resume", park_uncommitted))
        elif phase == "after-commit":
            def park_before_authority_confirmation(ticket, *, run_id=None, active=True):
                if not active:
                    raise AssertionError("Expected the original active capacity confirmation")
                park("workspace-committed-before-capacity-ack", run_id)

            stack.enter_context(patch.object(Ticket, "confirm", park_before_authority_confirmation))
        elif phase == "concurrent":
            report.send(("ready", None))
            if release.recv() != "go":
                raise AssertionError("Missing concurrent release")
        else:
            raise AssertionError("Unknown fixture phase")

        # Actual authenticated WSGI request. No simulated receipt or database
        # writes from the test child outside the real externally exposed route.
        status, _, payload = fixtures.V3Routes.call(caller, path, data=command)
        report.send(("reply", (status, payload)))


@unittest.skipUnless(os.name == "posix" and all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted Linux native tools and POSIX process signals")
class LocalRenderRecoveryTests(unittest.TestCase):
    call = fixtures.V3Routes.call
    plan = fixtures.V3Routes.plan
    admit = fixtures.V3Routes.admit

    def setUp(self):
        fixtures.V3Routes.setUp(self)
        self.enterContext(patch.dict("os.environ", {"CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_V3_LOCAL_RENDER_RECOVERY": "1"}))
        self.no_network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        self.studio = Studio(self.root, "local-fixture-password")
        self.graph = V3Store(self.root, TrustedScope("owner", "default"))
        self.handlers = offline_handlers()
        submitted = self.admit(self.plan())
        self.assertEqual(submitted[0], 201, submitted[2])
        self.run = submitted[2]["id"]
        self.run_url = "/api/v3/runs/" + self.run
        self.intent_url = self.run_url + "/offline-render-recovery-intent"
        self.commands_url = self.run_url + "/offline-render-recovery-commands"
        actual_render = self.handlers["render"]

        def disk_is_full(context, destination):
            with patch("cutline.v3.media_probe.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
                return actual_render(context, destination)

        self.handlers["render"] = disk_is_full
        Worker(self.graph, handlers=self.handlers).run_until_idle(self.run)
        held = self.call(self.run_url)[2]
        self.assertEqual(held["state"], "hold")
        self.assertTrue(held["public_error"].startswith("MEDIA_DISK_SPACE:"))
        self.original = self.graph.completed_assets(self.run)
        self.assertTrue(self.original)
        self.saved_asset = AssetStore(self.graph).get(next(iter(self.original.values())))
        self.saved_bytes = AssetStore(self.graph).path(self.saved_asset, verify=True).read_bytes()

    @contextmanager
    def child_post(self, data, phase):
        ctx = multiprocessing.get_context("spawn")
        reports, report = ctx.Pipe(duplex=False)
        release, releases = ctx.Pipe(duplex=False)
        child = ctx.Process(target=_recovery_process, args=(
            str(self.root.root), self.commands_url, data, phase, report, release))
        with reports, report, release, releases:
            child.start()
            report.close()
            release.close()
            try:
                yield child, reports, releases
            finally:
                if child.is_alive():
                    child.kill()
                child.join(15)
                self.assertFalse(child.is_alive(), "Fixture child did not terminate")
                child.close()

    def child_report(self, reports):
        self.assertTrue(reports.poll(30), "Fixture child did not report its real WSGI boundary")
        return reports.recv()

    def kill_at(self, data, phase, witness):
        with self.child_post(data, phase) as (child, reports, _):
            self.assertEqual(self.child_report(reports), (witness, self.run))
            self.assertTrue(child.is_alive())
            child.kill()
            child.join(15)
            self.assertEqual(child.exitcode, -signal.SIGKILL)
            # The boundary signal came before the WSGI response; Ctrl-C,
            # exception-catching, and a successful ACK do not count.
            self.assertTrue(reports.poll(5), "Killed child must close its response pipe")
            with self.assertRaises(EOFError):
                reports.recv()

    def command(self):
        result = self.call(self.intent_url)
        self.assertEqual(result[0], 200, result[2])
        self.assertIs(result[2]["may_start_paid_work"], False)
        return {"api_version": API_VERSION, "intent_version": INTENT, "intent": ACTION,
                "request_id": "rr_" + uuid4().hex, "execution_digest": result[2]["execution_digest"],
                "incarnation": result[2]["incarnation"], "confirmed_offline": True}

    def exact_outcome(self, data):
        return self.call(self.commands_url + "/" + data["request_id"])

    def finance(self):
        with self.root.tx(False) as cx:
            return {name: cx.execute("SELECT * FROM " + name + " ORDER BY rowid").fetchall()
                    for name in ("v3_spend_reservations", "v3_spend_events", "budget_records")}

    def resumes(self):
        with self.root.tx(False) as cx:
            return cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND kind='resume'",
                              (self.run,)).fetchone()[0]

    def slot(self):
        authority = self.studio.tenants.admission
        with authority.root.tx(False) as cx:
            row = cx.execute("SELECT reservation_id,new_run,state,version,run_id FROM admission_slots "
                             "WHERE account='owner' AND workspace='default' AND kind='v3' AND run_id=?",
                             (self.run,)).fetchone()
        self.assertIsNotNone(row)
        return dict(row)

    def verified_sibling(self, path=None):
        if path is None:
            prior = self.admit(self.plan())
            self.assertEqual(prior[0], 201, prior[2])
            Worker(self.graph, handlers=offline_handlers()).run_until_idle(prior[2]["id"])
            path = "/api/v3/runs/" + prior[2]["id"]
        result = self.call(path)[2]
        self.assertEqual(result["state"], "review")
        technical = self.call(path + "/export-technical-status")[2]
        self.assertEqual(technical["reason"], "VERIFY_PASSED")
        assets = AssetStore(self.graph)
        files = {item["label"]: assets.get(item["revision_id"]) for item in result["exports"]
                 if item["label"] in {"Clean video", "Captions"}}
        self.assertEqual(set(files), {"Clean video", "Captions"})
        return path, technical, {name: (asset.revision_id, assets.path(asset, verify=True).read_bytes())
                                 for name, asset in files.items()}

    def test_lost_admission_confirmation_keeps_exact_committed_command_and_local_assets(self):
        self.assertEqual(self.call(self.intent_url, headers={"HTTP_AUTHORIZATION": ""})[0], 401)
        with patch.object(self.studio, "v3_local_render_recovery", False):
            self.assertEqual(self.call(self.intent_url)[2]["code"], "LOCAL_RECOVERY_COMMAND_UNAVAILABLE")
        prior = self.verified_sibling()
        before = self.finance()
        self.studio.tenants.admission.refresh()
        original_slot = self.slot()
        self.assertEqual(original_slot["state"], "inactive")
        data = self.command()
        self.assertEqual(self.exact_outcome(data)[2]["outcome"], "unknown")
        other = self.studio.workspaces.create("Other offline recovery test workspace")
        new_scope = {"scope": other, "cookie": "reelfurnace-workspace=" + other,
                     "headers": {"HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/" + other}}
        for path, payload in ((self.intent_url, None), (self.commands_url + "/" + data["request_id"], None),
                              (self.commands_url, data)):
            foreign = self.call(path, data=payload, **new_scope)
            self.assertEqual((foreign[0], foreign[2]["code"]), (404, "LOCAL_RECOVERY_COMMAND_UNAVAILABLE"))
        self.assertEqual(self.slot(), original_slot)
        self.assertEqual(self.call(self.commands_url, data={**data, "confirmed_offline": False})[0], 400)
        self.assertEqual(self.resumes(), 0)
        self.kill_at(data, "after-commit", "workspace-committed-before-capacity-ack")
        self.assertEqual(self.resumes(), 1)
        self.assertEqual(self.slot(), {**original_slot, "state": "pending"})
        receipt = self.exact_outcome(data)[2]
        self.assertEqual(receipt["outcome"], "local_transition_committed")
        self.assertIs(receipt["provider_dispatch_authorized"], False)
        foreign = self.call(self.commands_url + "/" + data["request_id"], **new_scope)
        self.assertEqual((foreign[0], foreign[2]["code"]), (404, "LOCAL_RECOVERY_COMMAND_UNAVAILABLE"))
        self.assertNotIn("outcome", foreign[2])
        self.assertEqual(self.graph.completed_assets(self.run), self.original)
        self.assertEqual(self.finance(), before)
        reopened = Store(self.root.root, require_existing=True)
        self.studio = Studio(reopened, "local-fixture-password")
        self.assertEqual(self.call(self.commands_url, data=data)[::2], (200, receipt))
        self.assertEqual(self.exact_outcome(data)[2], receipt)
        self.studio.tenants.admission.refresh()
        self.assertEqual(self.slot(), {**original_slot, "state": "active"})
        self.assertEqual(self.call(self.commands_url, data={**data, "incarnation": "0" * 64})[0], 409)
        self.assertEqual(self.call(self.commands_url, data={**data, "request_id": "rr_" + uuid4().hex})[0], 409)
        worker = WorkspaceWorker(self.studio, None, "default", reopened)
        authority = self.studio.tenants.admission
        worker.set_dispatch_guard(lambda rid, **contract: authority.require_slot(None, "default", rid, **contract))
        for _ in range(10):
            if not worker.tick():
                break
        self.assertEqual(self.call(self.run_url)[2]["state"], "review")
        self.assertEqual(AssetStore(self.graph).path(self.saved_asset, verify=True).read_bytes(), self.saved_bytes)
        self.assertEqual(self.resumes(), 1)
        self.assertEqual(self.finance(), before)
        self.assertEqual(self.verified_sibling(prior[0]), prior)
        self.studio.tenants.admission.refresh()
        self.assertEqual(self.slot(), original_slot)
        self.no_network.assert_not_called()

    def test_sigkill_before_receipt_then_multi_process_same_id_and_distinct_rehold_race(self):
        before = self.finance()
        self.studio.tenants.admission.refresh()
        original_slot = self.slot()
        self.assertEqual(original_slot["state"], "inactive")
        data = self.command()
        self.kill_at(data, "before-commit", "workspace-write-uncommitted")
        self.assertEqual(self.resumes(), 0)
        self.assertEqual(self.exact_outcome(data)[2]["outcome"], "unknown")
        self.assertEqual(self.slot(), {**original_slot, "state": "pending"})
        self.studio.tenants.admission.refresh()
        self.assertEqual(self.slot(), original_slot)
        with self.root.tx(False) as cx:
            self.assertIsNone(cx.execute("SELECT 1 FROM sqlite_schema WHERE name=?", (TABLE,)).fetchone())
        self.assertEqual(self.call(self.run_url)[2]["state"], "hold")
        self.assertEqual(self.graph.completed_assets(self.run), self.original)
        self.assertEqual(self.command()["incarnation"], data["incarnation"])
        # Each client starts its own Studio/process before release. Both send
        # exactly the same command bytes/ID on the same authentic workspace.
        with self.child_post(data, "concurrent") as first, self.child_post(data, "concurrent") as second:
            for _, reports, _ in (first, second):
                self.assertEqual(self.child_report(reports), ("ready", None))
            for _, _, releases in (first, second):
                releases.send("go")
            replies = []
            for child, reports, _ in (first, second):
                tag, value = self.child_report(reports)
                self.assertEqual(tag, "reply")
                replies.append(value)
                child.join(15)
                self.assertEqual(child.exitcode, 0)
        self.assertEqual(sorted(status for status, _ in replies), [200, 201])
        receipt = replies[0][1]
        self.assertEqual(replies[1][1], receipt)
        self.assertEqual(self.exact_outcome(data)[2], receipt)
        self.assertEqual(self.call(self.commands_url, data=data)[::2], (200, receipt))
        self.assertEqual(self.resumes(), 1)
        self.assertEqual(self.slot(), {**original_slot, "state": "active"})
        self.assertEqual(self.graph.completed_assets(self.run), self.original)
        # A real second disk hold creates a new incarnation, not a new run.
        # The old committed ID remains replay-only even if the state is held.
        Worker(self.graph, handlers=self.handlers).run_until_idle(self.run)
        self.assertEqual(self.call(self.run_url)[2]["state"], "hold")
        self.assertEqual(self.call(self.commands_url, data=data)[::2], (200, receipt))
        next_command = self.command()
        self.assertNotEqual(next_command["incarnation"], data["incarnation"])
        self.assertEqual(self.call(self.commands_url, data={**data, "incarnation": next_command["incarnation"]})[0], 409)
        self.assertEqual(self.resumes(), 1)
        competing = {**next_command, "request_id": "rr_" + uuid4().hex}
        with ThreadPoolExecutor(max_workers=2) as both:
            results = list(both.map(lambda item: self.call(self.commands_url, data=item), (next_command, competing)))
        self.assertEqual(sorted(result[0] for result in results), [201, 409])
        next_receipt = next(result[2] for result in results if result[0] == 201)
        loser = competing if next_receipt["request_id"] == next_command["request_id"] else next_command
        self.assertEqual(self.exact_outcome(loser)[2]["outcome"], "unknown")
        self.assertEqual(self.exact_outcome(data)[2], receipt)
        self.assertEqual(self.resumes(), 2)
        self.assertEqual(self.graph.completed_assets(self.run), self.original)
        self.assertEqual(self.finance(), before)
        self.no_network.assert_not_called()

    def park_first_normalizer(self, work, stopped, budget_seconds):
        ffmpeg = Path(shutil.which("ffmpeg")).resolve(strict=True)
        real_run, real_popen = ToolRunner.run, subprocess.Popen

        def is_normalizer(output):
            target = Path(output)
            # Worker adds its own node-* temp directory outside Render's
            # v3-render-* directory. Match only this first native normalizer.
            return (target.name == "segment_000.mp4" and target.parent.name.startswith("v3-render-")
                    and target.parent.parent.name.startswith("node-") and target.parent.parent.parent == work)

        def bounded_run(runner, tool, args, **kwargs):
            if tool == "ffmpeg" and is_normalizer(args[-1]):
                self.assertGreater(kwargs["timeout"], budget_seconds)
                kwargs = {**kwargs, "timeout": budget_seconds}
            return real_run(runner, tool, args, **kwargs)

        def park_native_process(command, **kwargs):
            process = real_popen(command, **kwargs)
            if not is_normalizer(command[-1]):
                return process
            try:
                self.assertTrue(kwargs["start_new_session"])
                self.assertEqual(Path(command[command.index("--") + 1]).resolve(strict=True), ffmpeg)
                image = Path("/proc") / str(process.pid) / "exe"
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        if image.samefile(ffmpeg):
                            self.assertEqual(os.getpgid(process.pid), process.pid)
                            os.killpg(process.pid, signal.SIGSTOP)
                            self.assertIsNone(process.poll())
                            self.assertTrue(image.samefile(ffmpeg))
                            stopped.append(process)
                            return process
                    except FileNotFoundError:
                        pass
                    time.sleep(0.005)
                self.fail("The ordinary Render normalizer did not reach the expected native executable.")
            except BaseException:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
                process.stdout.close()
                process.stderr.close()
                raise

        return bounded_run, park_native_process

    def test_real_local_render_timeout_recovery_preserves_earlier_command_and_export(self):
        prior = self.verified_sibling()
        before = self.finance()
        old = self.command()
        status, _, old_receipt = self.call(self.commands_url, data=old)
        self.assertEqual(status, 201, old_receipt)
        self.assertEqual(self.resumes(), 1)
        original_slot = self.slot()
        self.assertEqual(original_slot["state"], "active")

        work = AssetStore(self.graph).private_directory("work")
        scratch_before = set(work.iterdir())
        stopped = []
        budget_seconds = 2.0
        bounded_run, park_native_process = self.park_first_normalizer(work, stopped, budget_seconds)

        def run_an_actual_timeout(expected_attempts):
            # Change only the normalizer process budget. The live timeout owns
            # its failed attempt, durable hold, teardown and output cleanup.
            self.assertEqual(stopped, [])
            with patch.object(ToolRunner, "run", new=bounded_run), patch(
                    "cutline.v3.media_probe.subprocess.Popen", side_effect=park_native_process):
                worker = WorkspaceWorker(self.studio, None, "default", self.root)
                authority = self.studio.tenants.admission
                worker.set_dispatch_guard(lambda rid, **contract: authority.require_slot(None, "default", rid, **contract))
                self.assertTrue(worker.tick())
            normalizer, = stopped
            stopped.clear()
            self.assertEqual(normalizer.returncode, -signal.SIGKILL)
            self.assertTrue(normalizer.stdout.closed and normalizer.stderr.closed)
            self.assertEqual(set(work.iterdir()), scratch_before)
            held = self.call(self.run_url)[2]
            self.assertEqual((held["state"], held["exports"]), ("hold", []))
            self.assertTrue(held["public_error"].startswith("MEDIA_TIMEOUT:"))
            self.assertEqual(self.graph.completed_assets(self.run), self.original)
            with self.root.tx(False) as cx:
                attempts = cx.execute("SELECT a.state,a.transport,a.receipt,a.asset_revision_id "
                                      "FROM v3_attempts a JOIN v3_nodes n USING (run_id,node_id) "
                                      "WHERE a.run_id=? AND n.kind='render' ORDER BY a.rowid", (self.run,)).fetchall()
                self.assertEqual([tuple(row) for row in attempts], [("failed", "local", None, None)] * expected_attempts)
                self.assertFalse(cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='attempt_limit'",
                                            (self.run,)).fetchone())
            self.studio.tenants.admission.refresh()
            self.assertEqual(self.slot(), {**original_slot, "state": "inactive"})
            return held

        def expected_timeout_incarnation():
            # Construct the protocol's canonical command binding independently
            # from committed graph rows, without calling the product guard or
            # changing its cap. Check equivalence against an available server
            # intent first, then construct the otherwise matching capped intent.
            revision = self.graph.load_revision(self.run)
            with self.root.tx(False) as cx:
                rows = cx.execute("SELECT node_id,kind,state,generation,asset_revision_id FROM v3_nodes "
                                  "WHERE run_id=? ORDER BY ordinal", (self.run,)).fetchall()
                failed, = [row for row in rows if row["kind"] == "render" and row["state"] == "failed"]
                attempt = cx.execute("SELECT id,request_digest FROM v3_attempts WHERE run_id=? AND node_id=? "
                                     "ORDER BY rowid DESC LIMIT 1", (self.run, failed["node_id"])).fetchone()
                events = cx.execute("SELECT id,kind,detail FROM v3_events WHERE run_id=? AND node_id=? "
                                    "ORDER BY id", (self.run, failed["node_id"])).fetchall()
                claims = [event["id"] for event in events if event["kind"] == "local_claim"]
                failure, = [event for event in events if event["id"] > claims[-1]]
                self.assertEqual(failure["kind"], "failed")
                self.assertTrue(failure["detail"].startswith("MEDIA_TIMEOUT:"))
                self.assertEqual(failed["generation"], len(claims))
                tail = cx.execute("SELECT max(id) FROM v3_events WHERE run_id=?", (self.run,)).fetchone()[0]
                count = cx.execute("SELECT count(*) FROM v3_attempts WHERE run_id=?", (self.run,)).fetchone()[0]
            return digest_json({"schema_version": INTENT, "scope": {"account_id": "owner", "workspace_id": "default"},
                                "run_id": self.run, "execution_digest": revision.digest, "last_run_event": tail,
                                "attempt_count": count, "render_attempt_id": attempt["id"],
                                "render_attempt_digest": attempt["request_digest"], "render_claim_event": claims[-1],
                                "render_failure_event": failure["id"], "render_failure_code": "MEDIA_TIMEOUT",
                                "nodes": [[row["node_id"], row["state"], row["generation"], row["asset_revision_id"]]
                                          for row in rows]})

        self.assertEqual(MAX_LOCAL_ATTEMPTS, 3, "Fixture proves both sides of the current worker threshold")
        held = run_an_actual_timeout(MAX_LOCAL_ATTEMPTS - 1)

        self.studio = Studio(Store(self.root.root, require_existing=True), "local-fixture-password")
        status, _, view = self.call(self.run_url + "/offline-recovery")
        self.assertEqual(status, 200, view)
        self.assertEqual(view["recovery"]["local_resume"]["reason_code"], "READY_LOCAL_RESUME")
        self.assertIs(view["recovery"]["local_resume"]["may_start_paid_work"], False)
        current = self.command()
        self.assertEqual(current["execution_digest"], old["execution_digest"])
        self.assertNotEqual(current["incarnation"], old["incarnation"])
        self.assertEqual(current["incarnation"], expected_timeout_incarnation())
        self.assertEqual(self.exact_outcome(current)[2]["outcome"], "unknown")
        self.assertEqual(self.call(self.commands_url, data=old)[::2], (200, old_receipt))
        self.assertEqual(self.call(self.commands_url, data={**old, "request_id": current["request_id"]})[0], 409)
        self.assertEqual(self.exact_outcome(current)[2]["outcome"], "unknown")
        self.assertEqual(self.call(self.run_url)[2], held)
        self.assertEqual(self.resumes(), 1)
        self.assertEqual(self.slot(), {**original_slot, "state": "inactive"})

        status, _, receipt = self.call(self.commands_url, data=current)
        self.assertEqual(status, 201, receipt)
        self.assertEqual(receipt["outcome"], "local_transition_committed")
        self.assertIs(receipt["provider_dispatch_authorized"], False)
        self.assertEqual(self.exact_outcome(current)[2], receipt)
        self.assertEqual(self.exact_outcome(old)[2], old_receipt)
        self.assertEqual(self.call(self.commands_url, data=current)[::2], (200, receipt))
        self.assertEqual(self.resumes(), 2)
        self.assertEqual(self.slot(), original_slot)
        queued = self.call(self.run_url)[2]
        self.assertEqual((queued["state"], queued["exports"]), ("queued", []))

        # Run the final legitimately admitted attempt and let native timeout
        # again. No later Worker claim has written the attempt-limit sentinel.
        exhausted = run_an_actual_timeout(MAX_LOCAL_ATTEMPTS)
        self.studio = Studio(Store(self.root.root, require_existing=True), "local-fixture-password")
        status, _, denial = self.call(self.intent_url)
        self.assertEqual((status, denial["code"]), (409, "LOCAL_RECOVERY_HELD"))
        exhausted_incarnation = expected_timeout_incarnation()
        self.assertNotIn(exhausted_incarnation, {old["incarnation"], current["incarnation"], "0" * 64})
        fresh = {**current, "request_id": "rr_" + uuid4().hex, "incarnation": exhausted_incarnation}
        status, _, denial = self.call(self.commands_url, data=fresh)
        self.assertEqual((status, denial["code"]), (409, "LOCAL_RECOVERY_HELD"))
        self.assertEqual(self.exact_outcome(fresh)[2]["outcome"], "unknown")
        self.assertEqual(self.call(self.commands_url, data=old)[::2], (200, old_receipt))
        self.assertEqual(self.call(self.commands_url, data=current)[::2], (200, receipt))
        self.assertEqual(self.exact_outcome(old)[2], old_receipt)
        self.assertEqual(self.exact_outcome(current)[2], receipt)
        self.assertEqual(self.call(self.run_url)[2], exhausted)
        self.assertEqual(self.resumes(), 2)
        self.assertEqual(self.slot(), {**original_slot, "state": "inactive"})
        self.assertEqual(self.graph.completed_assets(self.run), self.original)
        self.assertEqual(AssetStore(self.graph).path(self.saved_asset, verify=True).read_bytes(), self.saved_bytes)
        self.assertEqual(self.verified_sibling(prior[0]), prior)
        self.assertEqual(self.finance(), before)
        self.no_network.assert_not_called()

    def test_real_timeout_resumes_to_own_verified_render_and_captions(self):
        # A separate fresh ordinary two-shot run; the class's initial disk
        # hold is untouched and is not this run or its prior verified sibling.
        speech = synthesize_offline(SCRIPT, self.root.root / "timeout-fixture-planning.wav")
        manifest = fixture_manifest(2, speech_metadata=speech)
        plan = self.plan(count=2, manifest=manifest)
        self.studio.tenants.admission.refresh()
        before = self.finance()

        def admit_run(label):
            status, _, result = self.admit(plan, request_id=str(uuid4()))
            self.assertEqual(status, 201, (label, result))
            return result["id"], "/api/v3/runs/" + result["id"]

        def worker():
            value = WorkspaceWorker(self.studio, None, "default", self.root)
            authority = self.studio.tenants.admission
            value.set_dispatch_guard(lambda rid, **contract: authority.require_slot(None, "default", rid, **contract))
            return value

        def drain(value):
            for _ in range(16):
                if not value.tick():
                    return
            self.fail("Bounded two-shot ordinary worker did not become idle.")

        sibling_id, sibling_url = admit_run("prior sibling")
        drain(worker())
        prior = self.verified_sibling(sibling_url)
        self.assertIn(b" --> ", prior[2]["Captions"][1])
        self.studio.tenants.admission.refresh()
        run_id, run_url = admit_run("fresh timeout target")
        self.assertEqual(len({self.run, sibling_id, run_id}), 3)
        original = self.call(run_url)[2]
        self.assertEqual((original["id"], original["state"], original["exports"]), (run_id, "queued", []))
        self.assertEqual(original["scope"], {"account_id": "owner", "workspace_id": "default"})
        self.assertEqual(len(original["storyboard"]), 2)
        self.assertEqual(original["revision_id"], "execution_" + original["execution_digest"])
        work = AssetStore(self.graph).private_directory("work")
        scratch_before = set(work.iterdir())
        stopped = []
        bounded_run, park_native_process = self.park_first_normalizer(work, stopped, 2.0)
        value = worker()
        with patch.object(ToolRunner, "run", new=bounded_run), patch(
                "cutline.v3.media_probe.subprocess.Popen", side_effect=park_native_process):
            drain(value)
        normalizer, = stopped
        self.assertEqual(normalizer.returncode, -signal.SIGKILL)
        self.assertTrue(normalizer.stdout.closed and normalizer.stderr.closed)
        self.assertEqual(set(work.iterdir()), scratch_before)
        held = self.call(run_url)[2]
        self.assertEqual((held["id"], held["execution_digest"], held["state"], held["exports"]),
                         (run_id, original["execution_digest"], "hold", []))
        self.assertTrue(held["public_error"].startswith("MEDIA_TIMEOUT:"))
        sources = self.graph.completed_assets(run_id)
        self.assertTrue(sources)
        self.studio.tenants.admission.refresh()
        status, _, intent = self.call(run_url + "/offline-render-recovery-intent")
        self.assertEqual(status, 200, intent)
        self.assertEqual((intent["run_id"], intent["execution_digest"], intent["scope"]),
                         (run_id, original["execution_digest"], original["scope"]))
        self.assertIs(intent["may_start_paid_work"], False)
        commands = run_url + "/offline-render-recovery-commands"
        command = {"api_version": API_VERSION, "intent_version": INTENT, "intent": ACTION,
                   "request_id": "rr_" + uuid4().hex, "execution_digest": intent["execution_digest"],
                   "incarnation": intent["incarnation"], "confirmed_offline": True}
        outcome = commands + "/" + command["request_id"]
        self.assertEqual(self.call(outcome)[2]["outcome"], "unknown")
        status, _, receipt = self.call(commands, data=command)
        self.assertEqual(status, 201, receipt)
        self.assertEqual((receipt["run_id"], receipt["request_id"], receipt["execution_digest"],
                          receipt["incarnation"], receipt["outcome"]),
                         (run_id, command["request_id"], original["execution_digest"],
                          intent["incarnation"], "local_transition_committed"))
        self.assertIs(receipt["provider_dispatch_authorized"], False)
        queued = self.call(run_url)[2]
        self.assertEqual((queued["id"], queued["revision_id"], queued["state"], queued["exports"]),
                         (run_id, original["revision_id"], "queued", []))
        self.assertEqual(self.graph.completed_assets(run_id), sources)

        # The artificial timeout is no longer installed. Only the real
        # ordinary workspace worker may publish the actual Render and Verify.
        drain(worker())
        result = self.call(run_url)[2]
        self.assertEqual((result["id"], result["execution_digest"], result["state"], result["scope"]),
                         (run_id, original["execution_digest"], "review", original["scope"]))
        self.assertIs(result["provider_dispatch_authorized"], False)
        tech_status, _, tech = self.call(run_url + "/export-technical-status")
        self.assertEqual((tech_status, tech["reason"]), (200, "VERIFY_PASSED"))
        self.assertEqual(tech["run_id"], run_id)
        self.assertEqual(tech["execution_revision_id"], original["revision_id"])
        self.assertEqual(tech["execution_digest"], original["execution_digest"])
        self.assertEqual((tech["scope"], tech["evidence"]["frame_count"], tech["evidence"]["fps"]),
                         (original["scope"], 720, 30))
        kept = self.graph.completed_assets(run_id)
        self.assertEqual({name: kept.get(name) for name in sources}, sources)
        exports = {row["label"]: row for row in result["exports"]}
        self.assertEqual(set(exports), {"Clean video", "Captions", "Technical evidence"})
        assets = AssetStore(self.graph)
        for label, node_kind, logical in (("Clean video", "render", "_render"),
                                           ("Captions", "captions", "_captions")):
            asset = assets.get(self.graph.artifact_for_run(run_id, logical))
            self.assertEqual(exports[label]["revision_id"], asset.revision_id)
            self.assertNotEqual(asset.revision_id, prior[2][label][0])
            self.assertEqual(exports[label]["url"], run_url + "/exports/" + asset.revision_id)
            code, _, wire = self.call(exports[label]["url"])
            self.assertEqual(code, 200)
            self.assertEqual(sha256(wire).hexdigest(), asset.sha256)
            self.assertEqual(wire, assets.path(asset, verify=True).read_bytes())
            self.assertEqual(len(wire), asset.size_bytes)
            if node_kind == "render":
                self.assertEqual(wire[4:8], b"ftyp")
                self.assertEqual(tech["evidence"]["render_revision_id"], asset.revision_id)
            else:
                self.assertTrue(wire.startswith(b"WEBVTT") and b" --> " in wire)
                # VERIFY_PASSED checks the exact VTT bytes via logical assets;
                # its compact response does not expose a caption revision ID.
                self.assertEqual(tech["evidence"]["verification_revision_id"], exports["Technical evidence"]["revision_id"])
            with self.root.tx(False) as cx:
                producer = cx.execute(
                    "SELECT a.run_id,n.kind,a.state,a.transport,a.receipt,a.revision_id "
                    "FROM v3_assets v JOIN v3_attempts a ON a.id=v.producer_attempt_id "
                    "JOIN v3_nodes n ON n.run_id=a.run_id AND n.node_id=a.node_id "
                    "WHERE v.revision_id=? AND a.asset_revision_id=v.revision_id",
                    (asset.revision_id,)).fetchone()
                self.assertIsNotNone(producer)
                self.assertEqual(tuple(producer), (run_id, node_kind, "completed", "local", None, original["revision_id"]))
        with self.root.tx(False) as cx:
            attempts = cx.execute(
                "SELECT a.state,a.transport,a.receipt,a.asset_revision_id "
                "FROM v3_attempts a JOIN v3_nodes n USING (run_id,node_id) "
                "WHERE a.run_id=? AND n.kind='render' ORDER BY a.rowid", (run_id,)).fetchall()
            self.assertEqual([tuple(row) for row in attempts], [
                ("failed", "local", None, None), ("completed", "local", None, exports["Clean video"]["revision_id"])])
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND kind='resume'",
                                        (run_id,)).fetchone()[0], 1)
        self.assertEqual(self.call(outcome)[2], receipt)
        self.assertEqual(self.call(commands, data=command)[::2], (200, receipt))
        self.assertEqual(self.verified_sibling(sibling_url), prior)
        self.assertEqual(self.finance(), before)
        self.no_network.assert_not_called()

    def test_closed_attempt_identity_and_corrupt_command_receipts_fail_closed(self):
        data = self.command()
        original = self.finance()
        orphan = self.admit(self.plan())
        self.assertEqual(orphan[0], 201, orphan[2])
        orphan_id = orphan[2]["id"]
        with self.root.tx() as cx:
            saved = cx.execute("SELECT * FROM v3_nodes WHERE run_id=? AND state='failed'", (self.run,)).fetchone()
            cx.execute("UPDATE v3_runs SET state='hold',public_error=? WHERE id=?", (saved["reason"], orphan_id))
            cx.execute("UPDATE v3_nodes SET state='failed',reason=?,claim_token=?,generation=1 "
                       "WHERE run_id=? AND kind='render'", (saved["reason"], "7" * 32, orphan_id))
        orphan_path = "/api/v3/runs/" + orphan_id
        self.assertEqual(self.call(orphan_path + "/offline-render-recovery-intent")[2]["code"], "LOCAL_RECOVERY_HELD")
        with self.root.tx() as cx:
            cx.execute("UPDATE v3_nodes SET claim_token=? WHERE run_id=? AND node_id=?",
                       ("0" * 32, self.run, saved["node_id"]))
        self.assertEqual(self.call(self.intent_url)[2]["code"], "LOCAL_RECOVERY_HELD")
        with self.root.tx() as cx:
            cx.execute("UPDATE v3_nodes SET claim_token=? WHERE run_id=? AND node_id=?",
                       (saved["claim_token"], self.run, saved["node_id"]))
            cx.execute("UPDATE v3_attempts SET state='running' WHERE run_id=? AND claim_token=?",
                       (self.run, saved["claim_token"]))
        self.assertEqual(self.call(self.intent_url)[2]["code"], "LOCAL_RECOVERY_HELD")
        with self.root.tx() as cx:
            cx.execute("UPDATE v3_attempts SET state='failed' WHERE run_id=? AND claim_token=?",
                       (self.run, saved["claim_token"]))
        self.assertEqual(self.command()["incarnation"], data["incarnation"])
        self.assertEqual(self.call(self.commands_url, data=data)[0], 201)
        current = self.exact_outcome(data)[2]
        with self.root.tx(False) as cx:
            kind = cx.execute("SELECT kind FROM v3_events WHERE run_id=? AND id=?",
                              (self.run, current["binding_event"])).fetchone()[0]
            self.assertEqual(kind, BINDING_EVENT)

        # Simulate inconsistent retained historical rows by INSERT only on
        # an independent fixture run. Never disable the DDL guards or edit
        # the actual committed receipt. Deliberately construct well-formed
        # hashes where needed so comparing two loose JSON values cannot pass.
        service = OfflineRenderRecovery(api_for(self.studio, None, "default", self.root))
        other_digest = self.call(orphan_path)[2]["execution_digest"]
        for ix, defect in enumerate(("command_sha", "command_flag", "receipt_flag", "event_alias"), 1):
            request_id = "rr_" + uuid4().hex
            bad_command = {**data, "request_id": request_id, "execution_digest": other_digest,
                           "incarnation": (str(ix) * 64)}
            if defect == "command_flag":
                bad_command["confirmed_offline"] = 1
            with self.root.tx() as cx:
                command_sha = service._command_sha(orphan_id, bad_command)
                if defect == "command_sha":
                    command_sha = "f" * 64
                self.graph._event(cx, orphan_id, "resume", "Retained fixture only.")
                resume_event = cx.execute("SELECT last_insert_rowid()").fetchone()[0]
                detail = service._binding(orphan_id, data["request_id"] if defect == "event_alias" else request_id,
                                          other_digest, bad_command["incarnation"], command_sha, resume_event)
                self.graph._event(cx, orphan_id, BINDING_EVENT, detail)
                binding_event = cx.execute("SELECT last_insert_rowid()").fetchone()[0]
                receipt = service._document(orphan_id, request_id, other_digest, bad_command["incarnation"],
                                            command_sha, resume_event, binding_event)
                if defect == "receipt_flag":
                    receipt["provider_dispatch_authorized"] = 0
                cx.execute(f"INSERT INTO {TABLE} VALUES (?,?,?,?,?,?,?,?)", (
                    request_id, orphan_id, bad_command["incarnation"], command_sha, canonical(bad_command),
                    binding_event, canonical(receipt), digest_json(receipt)))
            rejected = self.call(orphan_path + "/offline-render-recovery-commands/" + request_id)
            self.assertEqual((rejected[0], rejected[2]["code"]), (503, "LOCAL_RECOVERY_OUTCOME_UNCONFIRMED"))
            self.assertNotIn("outcome", rejected[2])
        self.assertEqual(self.exact_outcome(data)[2], current)
        self.assertEqual(self.resumes(), 1)
        self.assertEqual(self.finance(), original)
        self.no_network.assert_not_called()

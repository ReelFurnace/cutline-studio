"""Hosted exact durable private gain Worker, independent Verify and rollback."""
from dataclasses import replace
import fcntl
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline.admission import AdmissionIndex
from cutline.db import Conflict, Store
from cutline.v3 import private_gain_execution as runtime
from cutline.v3 import private_gain_execution_revision as gain_revision
from cutline.v3.assets import AssetStore
from cutline.v3.execution import digest_json
from cutline.v3.private_claimed_export import reopen_private_claimed_export
from cutline.v3.private_gain_execution_revision import compile_private_gain_render_revision
from cutline.v3.private_gain_revision import compile_private_gain_execution
from cutline.v3.private_gain_vault import enroll_private_gain_vault, existing_private_gain_assets
from cutline.v3.private_gain_worker import PrivateGainWorker
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from test_v3_private_gain_admission import _parent, _SCOPE


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media tools")
class PrivateGainExecutionHostedTests(unittest.TestCase):
    def test_active_render_and_fresh_verify_commit_once_and_interrupted_verify_does_not(self):
        with TemporaryDirectory() as name, patch("socket.socket", side_effect=AssertionError(
                "No network in private gain")) as network:
            root = Path(name)
            legacy = Store(root / "private", allow_legacy_key=False)
            old = V3Store(legacy, _SCOPE, private_narrated_worker=True)
            parent, original_verify, original = _parent(root, old)
            original_run, original_assets = old.get_run(parent), old.completed_assets(parent)
            original_read = AssetStore(old)
            retained = {key: original_read.get(original_assets[key])
                        for key in ("_render", "_captions", "voice")}
            saved_bytes = {key: original_read.path(asset, verify=True).read_bytes() for key, asset in retained.items()}

            for mode in ({"private_gain_admission": True}, {"private_gain_execution": True}):
                with self.assertRaises(Conflict):
                    V3Store(legacy, _SCOPE, initialize=False, **mode)
            enroll_private_gain_vault(legacy)
            parked_store = V3Store(legacy, _SCOPE, initialize=False, private_gain_admission=True)
            basis = compile_private_gain_execution(parent_run_id=parent, parent_verify_attempt_id=original_verify,
                parent_receipt_sha256=digest_json(original), asset_store=existing_private_gain_assets(parked_store))
            parked = parked_store.create(basis, request_id="gain-parked-predecessor")
            parked_before = parked_store.get_run(parked)
            ordinary = V3Store(legacy, _SCOPE, initialize=False)
            store = V3Store(legacy, _SCOPE, initialize=False, private_gain_execution=True)
            with self.assertRaises(Conflict):
                V3Store(legacy, _SCOPE, private_gain_execution=True)
            work = legacy.root / "v3" / "work"
            moved_work = work.with_name("work-fixture-saved")
            work.rename(moved_work)
            try:
                with self.assertRaises(Conflict):
                    PrivateGainWorker(store, handlers=runtime.private_gain_execution_handlers())
                self.assertFalse(work.exists())
            finally:
                moved_work.rename(work)
            foreign = Store(root / "foreign", allow_legacy_key=False)
            foreign_core = V3Store(foreign, _SCOPE)
            AssetStore(foreign_core).private_directory("work")
            enroll_private_gain_vault(foreign)
            other = V3Store(foreign, _SCOPE, initialize=False, private_gain_execution=True)
            for bad, bad_store in ((parked, ordinary), (parked, other), (str(uuid4()), store)):
                with self.assertRaises(Conflict):
                    compile_private_gain_render_revision(bad, execution_store=bad_store)
            graph = compile_private_gain_render_revision(parked, execution_store=store)
            with self.assertRaises(Conflict):
                ordinary.create(graph, request_id="ordinary-does-not-admit-gain")
            with self.assertRaises(Conflict):
                store.create(graph, request_id="execution-rejects-hooks", precondition=lambda _: None)

            # The real compile succeeds before the final writer. Changing
            # retained parent bytes in that gap must not admit an execution.
            parent_caption = original_read.path(retained["_captions"], verify=True)
            parent_caption_saved = parent_caption.with_name("caption-fixture-saved")
            genuine_compile = gain_revision.compile_private_gain_render_revision

            def change_retained_parent(*args, **kwargs):
                compiled = genuine_compile(*args, **kwargs)
                parent_caption.rename(parent_caption_saved)
                parent_caption.write_bytes(bytes(len(saved_bytes["_captions"])))
                return compiled

            try:
                with patch.object(gain_revision, "compile_private_gain_render_revision",
                                  side_effect=change_retained_parent) as real_preflight:
                    with self.assertRaises(Conflict):
                        store.create(graph, request_id="gain-parent-bytes-changed")
                real_preflight.assert_called_once()
                self.assertTrue(parent_caption_saved.exists())
            finally:
                if parent_caption_saved.exists():
                    parent_caption_saved.replace(parent_caption)
            with store.tx(False) as cx:
                self.assertIsNone(cx.execute("SELECT 1 FROM v3_runs WHERE request_id=?",
                                            ("gain-parent-bytes-changed",)).fetchone())

            run = store.create(graph, request_id="gain-run-completed")
            self.assertEqual(store.create(graph, request_id="gain-run-completed"), run)
            self.assertIsNone(ordinary.get_run(run))
            self.assertIsNone(ordinary.claim_next(run))
            self.assertIsNone(parked_store.claim_next(parked))
            self.assertIsNone(store.claim_next(run))
            self.assertFalse(Worker(store, handlers=runtime.private_gain_execution_handlers()).tick(run))
            self.assertEqual(store.get_run(run)["attempt_count"], 0)
            self.assertEqual(store.get_run(run)["state"], "queued")
            with self.assertRaises(Conflict):
                PrivateGainWorker(ordinary)
            with self.assertRaises(Conflict):
                PrivateGainWorker(parked_store)
            self.assertNotEqual(run, parked)

            handlers = runtime.private_gain_execution_handlers()
            real_render = handlers["render"]
            seen = []

            def fenced_render(context, destination):
                for reader in (store, ordinary):
                    with self.assertRaisesRegex(Conflict, "no dispatch"):
                        reader.record_fixture_dispatch(context.claim)
                with self.assertRaises(Conflict):
                    ordinary.fail(context.claim)
                seen.append(context.claim.attempt_id)
                return real_render(context, destination)

            handlers["render"] = fenced_render
            with patch("cutline.v3.speech_media.synthesize_pinned_fixture",
                       side_effect=AssertionError("No synthesis in the gain child")) as no_tts:
                worker = PrivateGainWorker(store, handlers=handlers)
                self.assertTrue(worker.tick(run))
                self.assertEqual(len(seen), 1)
                self.assertEqual(set(store.completed_assets(run)), {"_render"})
                with self.assertRaises(Conflict):
                    runtime.reopen_private_gain_execution(store, run)
                render_id = store.completed_assets(run)["_render"]
                render_asset = worker.assets.get(render_id)
                self.assertNotEqual(render_asset.sha256, retained["_render"].sha256)
                with patch.object(runtime, "_fresh_verification", wraps=runtime._fresh_verification) as fresh:
                    self.assertTrue(worker.tick(run))
                fresh.assert_called_once()
                self.assertEqual(fresh.call_args.args[4], render_asset)
                self.assertFalse(worker.tick(run))
                restarted_legacy = Store(legacy.root, allow_legacy_key=False, require_existing=True)
                restarted = V3Store(restarted_legacy, _SCOPE, initialize=False, private_gain_execution=True)
                result = runtime.reopen_private_gain_execution(restarted, run)
                self.assertEqual(result["render"]["attempt_id"], seen[0])
                self.assertNotEqual(result["attempt_id"], seen[0])
                self.assertEqual(result["render"]["asset_revision_id"], render_id)
                self.assertEqual(result["parent_receipt_sha256"], digest_json(original))
                self.assertEqual(result["caption"]["asset_revision_id"], retained["_captions"].revision_id)
                self.assertFalse(result["publication_authorized"])
                self.assertEqual(result["creative_verdict"], "not_assessed")
                self.assertEqual(result["measurements"]["gain"]["outcome"], "gain_verified")
                self.assertEqual(result["measurements"]["gain"]["original_pcm_sha256"],
                                 original["measurements"]["reference_pcm_sha256"])
                self.assertEqual(restarted.get_run(run)["state"], "review")

                # Replace the same-size retained candidate only after actual
                # preflight and before Store.complete opens its final writer.
                # The two exact stages must each fail closed, not cache the
                # successful outside byte check or accept row metadata alone.
                for phase in ("render", "verify"):
                    with self.subTest(late_swap=phase):
                        swapped = restarted.create(graph, request_id="gain-writer-swap-" + phase)
                        gap_worker = PrivateGainWorker(restarted, handlers=runtime.private_gain_execution_handlers())
                        pinned_render = None
                        if phase == "verify":
                            self.assertTrue(gap_worker.tick(swapped))
                            pinned_render = restarted.completed_assets(swapped)["_render"]
                        original_preflight = runtime.gain_completion_preflight
                        observed = []

                        def swap_after_preflight(store_, claim, revision, assets):
                            original_preflight(store_, claim, revision, assets)
                            self.assertEqual(claim.run_id, swapped)
                            index = 0 if phase == "render" else 1
                            self.assertEqual(claim.node_id, graph.nodes[index].node_id)
                            if phase == "render":
                                with store_.tx(False) as cx:
                                    row, = cx.execute("SELECT revision_id FROM v3_assets WHERE producer_attempt_id=?",
                                                      (claim.attempt_id,)).fetchall()
                                render_id = row[0]
                            else:
                                render_id = pinned_render
                            media = assets.get(render_id)
                            path = assets.path(media, verify=True)
                            original_wire = path.read_bytes()
                            before = path.stat()
                            alternate = path.with_name(path.name + ".test-replacement")
                            alternate.write_bytes(bytes([original_wire[0] ^ 1]) + original_wire[1:])
                            alternate.replace(path)
                            observed.append((claim, path, original_wire, render_id))
                            self.assertEqual(path.stat().st_size, before.st_size)
                            self.assertNotEqual(path.stat().st_ino, before.st_ino)

                        try:
                            with patch.object(runtime, "gain_completion_preflight", side_effect=swap_after_preflight), patch.object(
                                    runtime, "_require_terminal_candidate_bytes",
                                    wraps=runtime._require_terminal_candidate_bytes) as terminal_hash:
                                self.assertTrue(gap_worker.tick(swapped))
                            (claim, _, _, render_id), = observed
                            terminal_hash.assert_called_once()
                            self.assertEqual(terminal_hash.call_args.args[1].revision_id, render_id)
                            self.assertEqual(restarted.get_run(swapped)["state"], "hold")
                            self.assertEqual(restarted.completed_assets(swapped),
                                             {} if phase == "render" else {"_render": pinned_render})
                            with restarted.tx(False) as cx:
                                history = cx.execute("SELECT id,state,transport,receipt,asset_revision_id "
                                                     "FROM v3_attempts WHERE run_id=? AND node_id=? ORDER BY rowid",
                                                     (swapped, claim.node_id)).fetchall()
                                self.assertEqual([tuple(row) for row in history],
                                                 [(claim.attempt_id, "failed", "local", None, None)])
                                event = runtime._RENDER if phase == "render" else runtime._VERIFY
                                self.assertEqual(cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND kind=?",
                                                           (swapped, event)).fetchone()[0], 1)
                                self.assertEqual(cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND kind=?",
                                                           (swapped, runtime._SUCCESS)).fetchone()[0], 0)
                        finally:
                            for _, path, wire, _ in observed:
                                path.write_bytes(wire)
                        with self.assertRaises(Conflict):
                            runtime.reopen_private_gain_execution(restarted, swapped)
                        self.assertEqual(runtime.reopen_private_gain_execution(restarted, run), result)

                # A genuine Verify handler stages a real measured result and
                # Worker ingests it; interrupt just before successful complete.
                class CutPower(BaseException):
                    pass

                incomplete = restarted.create(graph, request_id="gain-verify-interrupted")
                crash_worker = PrivateGainWorker(restarted, handlers=runtime.private_gain_execution_handlers())
                self.assertTrue(crash_worker.tick(incomplete))
                second_render = restarted.completed_assets(incomplete)["_render"]

                def interrupt_verify(context, asset_revision_id):
                    self.assertEqual(context.node.kind, "verify")
                    self.assertEqual(crash_worker.assets.get(asset_revision_id).kind, "json")
                    with self.assertRaises(Conflict):
                        restarted.complete(replace(context.claim, token="0" * 32), asset_revision_id)
                    raise CutPower

                with patch.object(crash_worker, "_complete", side_effect=interrupt_verify), self.assertRaises(CutPower):
                    crash_worker.tick(incomplete)
                with restarted.tx(False) as cx:
                    self.assertEqual(cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND kind=?",
                                               (incomplete, runtime._VERIFY)).fetchone()[0], 1)
                    self.assertEqual(cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND kind=?",
                                               (incomplete, runtime._SUCCESS)).fetchone()[0], 0)
                self.assertEqual(restarted.completed_assets(incomplete), {"_render": second_render})
                with self.assertRaises(Conflict):
                    runtime.reopen_private_gain_execution(restarted, incomplete)
                ordinary.recover_interrupted()
                restarted.recover_interrupted()
                self.assertFalse(Worker(restarted, handlers=handlers).tick(incomplete))
                self.assertEqual(restarted.get_run(incomplete)["state"], "running")
                self.assertFalse(PrivateGainWorker(restarted, handlers=handlers).tick(incomplete))
                self.assertEqual(restarted.get_run(incomplete)["state"], "hold")
                self.assertIn("PRIVATE_NATIVE_INTERRUPTED", restarted.get_run(incomplete)["public_error"])
                with self.assertRaises(Conflict):
                    restarted.resume(incomplete)
                self.assertEqual(restarted.completed_assets(incomplete), {"_render": second_render})
                self.assertEqual(runtime.reopen_private_gain_execution(restarted, run), result)
                no_tts.assert_not_called()

            self.assertEqual(parked_store.get_run(parked), parked_before)
            self.assertEqual(old.get_run(parent), original_run)
            self.assertEqual(old.completed_assets(parent), original_assets)
            self.assertEqual(reopen_private_claimed_export(old, parent, original_verify), original)
            self.assertEqual({key: original_read.path(asset, verify=True).read_bytes()
                             for key, asset in retained.items()}, saved_bytes)
            with legacy.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            # Real installer races a real Worker ingest after the media
            # link is present, then gets the flock only after failed-ingest
            # cleanup. The initial bounded asset copy stays outside SQLite.
            raced = restarted.create(graph, request_id="gain-ingest-installer-race")
            race_worker = PrivateGainWorker(restarted, handlers=runtime.private_gain_execution_handlers())
            directory = race_worker.assets.directory
            original_files = {path.name for path in directory.iterdir()}
            identity = directory.stat()
            acquired = []
            contention = Event()
            errors = []
            real_flock, real_fsync = fcntl.flock, os.fsync
            candidate_links = []

            def install():
                try:
                    AdmissionIndex(legacy, lambda: ())
                except BaseException as exc:
                    errors.append(exc)
                    contention.set()

            installer = Thread(target=install, daemon=True)

            def observe_installer_flock(fd, operation):
                if current_thread() is installer and operation == fcntl.LOCK_EX:
                    # Verify actual kernel contention, not a scheduling delay.
                    try:
                        real_flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        contention.set()
                    else:
                        errors.append(AssertionError("App installation acquired the gain ingest lock early."))
                        contention.set()
                        return None  # Real nonblocking lock is held; the installer releases its fd.
                    result = real_flock(fd, operation)
                    acquired.append({path.name for path in directory.iterdir()})
                    return result
                return real_flock(fd, operation)

            def fault_after_link(fd):
                result = real_fsync(fd)
                target = os.fstat(fd)
                if (target.st_dev, target.st_ino) == (identity.st_dev, identity.st_ino):
                    new = {path.name for path in directory.iterdir()} - original_files
                    candidate_links.extend(name for name in new if name.startswith("asset_") and name.endswith(".mp4"))
                    installer.start()
                    self.assertTrue(contention.wait(10), "Legacy installer did not reach its physical flock.")
                    self.assertFalse(errors)
                    raise OSError("Controlled gain ingest directory sync failure")
                return result

            with patch.object(fcntl, "flock", side_effect=observe_installer_flock), patch.object(
                    os, "fsync", side_effect=fault_after_link):
                try:
                    self.assertTrue(race_worker.tick(raced))
                finally:
                    if installer.ident is not None:
                        installer.join(10)
            self.assertFalse(installer.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(len(candidate_links), 1)
            self.assertEqual(acquired, [original_files])
            self.assertEqual({path.name for path in directory.iterdir()}, original_files)
            with legacy.tx(False) as cx:
                self.assertIsNotNone(cx.execute("SELECT 1 FROM admission_authority").fetchone())
                attempts = cx.execute("SELECT id,transport,receipt,asset_revision_id FROM v3_attempts WHERE run_id=?",
                                      (raced,)).fetchall()
                self.assertEqual(len(attempts), 1)
                attempt, transport, receipt, asset = attempts[0]
                self.assertEqual((transport, receipt, asset), ("local", None, None))
                self.assertIsNone(cx.execute("SELECT 1 FROM v3_assets WHERE producer_attempt_id=?", (attempt,)).fetchone())
                self.assertIsNone(cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind=?",
                                             (raced, runtime._SUCCESS)).fetchone())

            # Later operator mount revokes both already-latched gain modes.
            for latched in (parked_store, restarted):
                for write in (False, True):
                    with self.assertRaises(Conflict), latched.tx(write):
                        self.fail("A mounted vault must never enter the private transaction.")
            for mode in ({"private_gain_admission": True}, {"private_gain_execution": True}):
                with self.assertRaises(Conflict):
                    V3Store(legacy, _SCOPE, initialize=False, **mode)
            with self.assertRaises(Conflict):
                runtime.reopen_private_gain_execution(restarted, run)
            network.assert_not_called()

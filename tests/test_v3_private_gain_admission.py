"""Hosted genuine narrated parent, private gain admission, no child claims."""
from contextlib import contextmanager
from dataclasses import replace
import fcntl
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline.admission import AdmissionIndex, TABLES
from cutline.db import Conflict, Store
from cutline.v3.api import APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical, digest_json
from cutline.v3.integration import capacity_snapshot
from cutline.v3.media_probe import probe_video
from cutline.v3.private_claimed_export import private_narrated_native_handlers, reopen_private_claimed_export
from cutline.v3.private_gain_revision import GAIN_COMPILER, _graph, compile_private_gain_execution
from cutline.v3.private_gain_vault import (_MARKER, enroll_private_gain_vault, existing_private_gain_assets,
                                           private_gain_admission_file_guard)
from cutline.v3.private_narrated_revision import compile_private_narrated_export
from cutline.v3.registry import offline_profiles
from cutline.v3.speech import compile_speech
from cutline.v3.speech_media import synthesize_pinned_fixture
from cutline.v3.store import UnsupportedSavedRevision, V3Store
from cutline.v3.worker import Worker
from test_v3_private_native_dialogue_mute import _clip, _plan
from tools.v3_caption_phrase_packet import PHRASES


_SCOPE = TrustedScope("owner", "default")


def _parent(root, store):
    assets = AssetStore(store)
    _, phrase = PHRASES[0]
    wav = root / "fixture-prior.wav"
    initial = synthesize_pinned_fixture(compile_speech("voice", phrase), wav, audio_id="voice", text=phrase)
    frames = -(-initial["sample_count"] * 30 // initial["sample_rate"])
    clips = {}
    for name, marker in (("shot_0", 4), ("shot_1", 1)):
        path = _clip(root, name + ".mp4", marker, wav)
        clips[name] = assets.ingest(path, asset_id=name, kind="video", metadata=probe_video(path),
                                    provenance="synthetic_offline").revision_id
    compiled = compile_private_narrated_export(canonical(_plan(phrase, frames)), capabilities=offline_profiles(),
                                               scope=_SCOPE, asset_bindings=clips)
    if not compiled.valid:
        raise AssertionError(compiled.issues)
    run = store.create(compiled.revision, request_id="original-native-narrated-private")
    handlers = private_narrated_native_handlers()
    verify, observed = handlers["verify"], []

    def capture(context, destination):
        value = verify(context, destination)
        observed.append(context.claim.attempt_id)
        return value

    handlers["verify"] = capture
    Worker(store, handlers=handlers).run_until_idle(run)
    state = store.get_run(run)
    if state["state"] != "review":
        raise AssertionError(state["public_error"])
    attempt, = observed
    receipt = reopen_private_claimed_export(store, run, attempt)
    return run, attempt, receipt


@unittest.skipUnless(all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native media toolchain")
class PrivateGainAdmissionHostedTests(unittest.TestCase):
    def test_exact_narrated_parent_binding_parks_child_without_claiming_or_rewriting_original(self):
        with TemporaryDirectory() as name, patch("socket.socket", side_effect=AssertionError("No network")) as network:
            root = Path(name)
            legacy = Store(root / "original", allow_legacy_key=False)
            native = V3Store(legacy, _SCOPE, private_narrated_worker=True)
            parent, verify, receipt = _parent(root, native)
            before = native.get_run(parent)
            previous_capacity = capacity_snapshot(legacy)
            old_outputs = native.completed_assets(parent)
            self.assertEqual(receipt["status"], "private_verified")
            old_assets = AssetStore(native)
            old_pins = {logical: old_assets.get(ident) for logical, ident in old_outputs.items()}

            with self.assertRaisesRegex(Conflict, "dedicated workspace"):
                V3Store(legacy, _SCOPE, initialize=False, private_gain_admission=True)
            enroll_private_gain_vault(legacy)
            enroll_private_gain_vault(legacy)  # Explicit same-vault enrollment is idempotent.
            gain = V3Store(legacy, _SCOPE, initialize=False, private_gain_admission=True)
            ordinary = V3Store(legacy, _SCOPE, initialize=False)
            with patch.object(Path, "mkdir", side_effect=AssertionError("Gain reads must not create folders")):
                source_store = existing_private_gain_assets(gain)
            base = {"parent_run_id": parent, "parent_verify_attempt_id": verify,
                    "parent_receipt_sha256": digest_json(receipt), "asset_store": source_store}

            # No initial/silence/default worker can opt into this branch, and
            # no media or new TTS runs after the genuine parent is produced.
            self.assertRaises(Conflict, V3Store, legacy, _SCOPE, initialize=False, private_gain_admission=True, private_narrated_worker=True)
            self.assertRaises(Conflict, V3Store, legacy, _SCOPE, initialize=False, private_gain_admission=True, long_silent_worker=True)
            self.assertRaises(Conflict, V3Store, legacy, TrustedScope("someone-else", "default"),
                              private_gain_admission=True)
            self.assertRaises(Conflict, V3Store, legacy, _SCOPE, private_gain_admission="true")
            with patch("cutline.v3.media_probe.ToolRunner.run", side_effect=AssertionError("No child media")) as tools:
                for changed in ({"parent_run_id": str(uuid4())}, {"parent_verify_attempt_id": str(uuid4())},
                                {"parent_receipt_sha256": "0" * 64}, {"asset_store": AssetStore(ordinary)}):
                    with self.subTest(input=tuple(changed)), self.assertRaises(Conflict):
                        compile_private_gain_execution(**{**base, **changed})
                # Same textual account/scope, different physical workspace.
                foreign = Store(root / "foreign", allow_legacy_key=False)
                V3Store(foreign, _SCOPE)
                copied = foreign.root / _MARKER
                copied.write_bytes((legacy.root / _MARKER).read_bytes())
                copied.chmod(0o600)
                with self.assertRaisesRegex(Conflict, "dedicated workspace"):
                    V3Store(foreign, _SCOPE, initialize=False, private_gain_admission=True)
                copied.unlink()
                enroll_private_gain_vault(foreign)
                foreign_gain = V3Store(foreign, _SCOPE, initialize=False, private_gain_admission=True)
                with self.assertRaisesRegex(Conflict, "dedicated workspace"):
                    existing_private_gain_assets(foreign_gain)  # It has no asset directory, and none is created.
                self.assertFalse((foreign.root / "v3" / "assets").exists())
                AssetStore(V3Store(foreign, _SCOPE, initialize=False))  # Fixture provisions its own empty asset directory.
                foreign_assets = existing_private_gain_assets(foreign_gain)
                with self.assertRaises(Conflict):
                    compile_private_gain_execution(**{**base, "asset_store": foreign_assets})
                # A real Store facade repointed to another physical DB cannot
                # borrow this vault's marker/root, including a cached handle.
                same = Store(legacy.root, allow_legacy_key=False, require_existing=True)
                cached = V3Store(same, _SCOPE, initialize=False, private_gain_admission=True)
                same.db = foreign.db
                with patch.object(same, "tx", side_effect=AssertionError("Reject repointed DB before opening it")):
                    with self.assertRaisesRegex(Conflict, "dedicated workspace"):
                        V3Store(same, _SCOPE, initialize=False, private_gain_admission=True)
                    with self.assertRaisesRegex(Conflict, "dedicated workspace"):
                        cached.list_runs()
                    with self.assertRaisesRegex(Conflict, "dedicated workspace"):
                        enroll_private_gain_vault(same)

                exact = compile_private_gain_execution(**base)
                self.assertEqual(exact.compiler_version, GAIN_COMPILER)
                self.assertEqual(exact, compile_private_gain_execution(**base))
                # Install in the exact gap after byte preflight but before gain
                # acquires its shared file lock. Use the real installer/file,
                # interrupt at its DB write to retain only the marker, then let
                # the real gain writer begin on this side of the serial order.
                marker = legacy.root / "admission-authority.id"
                lock_path = legacy.root / "admission.lock"
                real_legacy_tx = legacy.tx
                interleaves = []

                class InstallInterrupted(RuntimeError):
                    pass

                def stop_install_db_writer(write=True, **kwargs):
                    if write:
                        self.assertTrue(marker.is_file())
                        fd = os.open(lock_path, os.O_RDWR)
                        try:
                            with self.assertRaises(BlockingIOError):
                                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        finally:
                            os.close(fd)
                        raise InstallInterrupted
                    return real_legacy_tx(write, **kwargs)

                @contextmanager
                def install_first(workspace_root):
                    self.assertEqual(workspace_root, legacy.root)
                    if not interleaves:
                        interleaves.append(True)
                        with patch.object(legacy, "tx", side_effect=stop_install_db_writer):
                            with self.assertRaises(InstallInterrupted):
                                AdmissionIndex(legacy, lambda: ())
                        self.assertTrue(marker.is_file())
                        with real_legacy_tx(False) as cx:
                            self.assertFalse(TABLES & {r[0] for r in cx.execute(
                                "SELECT name FROM main.sqlite_schema WHERE type='table'")})
                    with private_gain_admission_file_guard(workspace_root):
                        yield

                try:
                    with patch("cutline.v3.private_gain_vault.private_gain_admission_file_guard", install_first):
                        with self.assertRaisesRegex(Conflict, "dedicated workspace"):
                            gain.create(exact, request_id="app-marker-after-preflight")
                    self.assertEqual(interleaves, [True])
                    with real_legacy_tx(False) as cx:
                        self.assertIsNone(cx.execute("SELECT id FROM v3_runs WHERE request_id=?",
                                                     ("app-marker-after-preflight",)).fetchone())
                finally:
                    # This synthetic removal is cleanup for the fixture, not a
                    # recovery action supported by gain or AdmissionIndex.
                    marker.unlink(missing_ok=True)

                installed = Store(root / "installed", allow_legacy_key=False)
                V3Store(installed, _SCOPE)
                AdmissionIndex(installed, lambda: ())
                before_authority = {path.name: path.read_bytes() for path in installed.root.iterdir() if path.is_file()}
                installed_tx = installed.tx

                def only_read_installed(write=True, **kwargs):
                    self.assertIs(write, False)
                    return installed_tx(write, **kwargs)

                with patch.object(installed, "tx", side_effect=only_read_installed), patch(
                        "cutline.v3.private_gain_vault.private_gain_admission_file_guard", side_effect=AssertionError("No file lock")):
                    with self.assertRaisesRegex(Conflict, "dedicated workspace"):
                        V3Store(installed, _SCOPE, initialize=False, private_gain_admission=True)
                    with self.assertRaisesRegex(Conflict, "dedicated workspace"):
                        enroll_private_gain_vault(installed)
                self.assertEqual({path.name: path.read_bytes() for path in installed.root.iterdir() if path.is_file()},
                                 before_authority)
                doc = exact.manifest
                self.assertEqual(doc["gain_q15"], 24_576)
                self.assertEqual(doc["original_pcm_sha256"], receipt["measurements"]["reference_pcm_sha256"])
                self.assertEqual(doc["source_recipe_sha256"], receipt["render_recipe_sha256"])
                self.assertEqual(doc["inputs"]["_original_voice"]["revision_id"], old_pins["voice"].revision_id)
                self.assertEqual(doc["inputs"]["_parent_render"]["sha256"], old_pins["_render"].sha256)
                self.assertEqual(doc["inputs"]["_captions"]["sha256"], old_pins["_captions"].sha256)
                self.assertEqual(doc["inputs"]["_parent_verification"]["sha256"], old_pins["_verification"].sha256)
                self.assertEqual({item["revision_id"] for item in doc["source_video"]},
                                 {old_pins["shot_0"].revision_id, old_pins["shot_1"].revision_id})

                # Shape-valid self-hashed input is not authority, and normal
                # store, legacy receipt hooks, and no-callback rules remain.
                changed = {**doc, "original_pcm_sha256": "1" * 64}
                forged = replace(exact, manifest_json=canonical(changed), nodes=_graph(changed))
                digest = digest_json(forged.content())
                forged = replace(forged, digest=digest, revision_id="execution_" + digest).verify()
                with self.assertRaises(Conflict):
                    gain.create(forged, request_id="self-hashed-gain")
                with self.assertRaises(Conflict):
                    ordinary.create(exact, request_id="wrong-reader-for-gain")
                with self.assertRaises(Conflict):
                    gain.create(exact, request_id="no-callbacks-for-gain", on_new_run=lambda *_: None)

                # Bytes changed after a successful compile are refused before a child is saved.
                raw = old_assets.path(old_pins["voice"], verify=True)
                original_bytes = raw.read_bytes()
                raw.chmod(0o600)
                try:
                    raw.write_bytes(original_bytes + b"x")
                    with self.assertRaises((Conflict, ValueError)):
                        gain.create(exact, request_id="changed-original-speech")
                finally:
                    raw.write_bytes(original_bytes)
                    raw.chmod(0o400)

                # A simulated cancellation between the independently checked
                # read and the child writer must fail in the writer boundary.
                real_tx = gain.tx
                cancellations = []

                def interleave(write=True, **kwargs):
                    if write and not cancellations:
                        with real_tx() as cx:
                            cx.execute("UPDATE v3_runs SET cancel_requested=1 WHERE id=?", (parent,))
                        cancellations.append(True)
                    return real_tx(write, **kwargs)

                try:
                    with patch.object(gain, "tx", side_effect=interleave), self.assertRaises(Conflict):
                        gain.create(exact, request_id="stale-parent-at-writer")
                    self.assertEqual(cancellations, [True])
                finally:
                    with real_tx() as cx:
                        cx.execute("UPDATE v3_runs SET cancel_requested=0 WHERE id=?", (parent,))
                with real_tx(False) as cx:
                    self.assertEqual(cx.execute("SELECT id FROM v3_runs").fetchone()[0], parent)
                    self.assertEqual(cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0], 1)

                # An independently opened file description is excluded
                # during the real SQLite write and through its commit.
                locks_held = []

                @contextmanager
                def observe_locked_writer(write=True, **kwargs):
                    with real_tx(write, **kwargs) as cx:
                        yield cx
                    if write:
                        fd = os.open(lock_path, os.O_RDWR)
                        try:
                            with self.assertRaises(BlockingIOError):
                                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            locks_held.append(True)
                        finally:
                            os.close(fd)

                with patch.object(gain, "tx", side_effect=observe_locked_writer):
                    saved = gain.create(exact, request_id="private-gain-admitted")
                    self.assertEqual(gain.create(exact, request_id="private-gain-admitted"), saved)
                self.assertEqual(locks_held, [True, True])
                self.assertFalse(marker.exists())
                self.assertNotEqual(saved, parent)
                restarted = V3Store(Store(legacy.root, allow_legacy_key=False, require_existing=True), _SCOPE,
                                    initialize=False, private_gain_admission=True)
                self.assertEqual(restarted.load_revision(saved), exact)
                parked = restarted.get_run(saved)
                self.assertEqual(parked["state"], "hold")
                self.assertFalse(parked["actions"]["resume"])
                self.assertFalse(parked["actions"]["cancel"])
                self.assertEqual(capacity_snapshot(legacy), previous_capacity)
                with self.assertRaises(Conflict):
                    restarted.resume(saved)
                with self.assertRaises(Conflict):
                    restarted.cancel(saved)

                # An altered hold is not hidden from the same ordinary
                # capacity snapshot and cannot be replayed as a valid park.
                with real_tx() as cx:
                    cx.execute("UPDATE v3_nodes SET generation=1 WHERE run_id=? AND node_id='render:gain'", (saved,))
                try:
                    self.assertIn(saved, capacity_snapshot(legacy))
                    with self.assertRaises(Conflict):
                        gain.create(exact, request_id="private-gain-admitted")
                finally:
                    with real_tx() as cx:
                        cx.execute("UPDATE v3_nodes SET generation=0 WHERE run_id=? AND node_id='render:gain'", (saved,))
                self.assertEqual(capacity_snapshot(legacy), previous_capacity)
                self.assertEqual(gain.create(exact, request_id="private-gain-admitted"), saved)
                for reader in (restarted, native, ordinary):
                    self.assertIsNone(reader.claim_next(saved))
                self.assertFalse(Worker(restarted, handlers={}).tick(saved))
                self.assertIsNone(ordinary.get_run(saved))
                self.assertNotIn(saved, [row["id"] for row in ordinary.list_runs()])
                with self.assertRaises(UnsupportedSavedRevision):
                    ordinary.load_revision(saved)
                with self.assertRaises(APIError) as opaque:
                    V3API(legacy, _SCOPE, enabled=True).run(saved)
                self.assertEqual(opaque.exception.code, "RUN_UNAVAILABLE")
                with self.assertRaises(Conflict):
                    restarted.complete(SimpleNamespace(run_id=saved), old_pins["_render"].revision_id)
                self.assertEqual(restarted.completed_assets(saved), {})
                with real_tx(False) as cx:
                    self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts WHERE run_id=?", (saved,)).fetchone()[0], 0)
                    self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
                self.assertEqual(native.get_run(parent), before)
                self.assertEqual(native.completed_assets(parent), old_outputs)
                self.assertEqual(reopen_private_claimed_export(native, parent, verify), receipt)
                for pin in old_pins.values():
                    old_assets.path(pin, verify=True)
                # A later app mount is explicitly unsupported, not silently
                # made rollback-compatible. In this synthetic vault the exact
                # legacy installer can mount; private gain then refuses even
                # the old open handle, leaving the existing admission alone.
                AdmissionIndex(legacy, lambda: ())
                self.assertTrue(marker.is_file())
                for access in (lambda: gain.create(exact, request_id="no-gain-after-legacy-mount"),
                               lambda: gain.get_run(saved), lambda: gain.load_revision(saved), gain.list_runs,
                               lambda: source_store.get(old_pins["voice"].revision_id),
                               lambda: V3Store(legacy, _SCOPE, initialize=False, private_gain_admission=True)):
                    with self.assertRaisesRegex(Conflict, "dedicated workspace"):
                        access()
                with real_legacy_tx(False) as cx:
                    self.assertIsNone(cx.execute("SELECT id FROM v3_runs WHERE request_id=?",
                        ("no-gain-after-legacy-mount",)).fetchone())
                    self.assertEqual(cx.execute("SELECT state FROM v3_runs WHERE id=?", (saved,)).fetchone()[0], "hold")
                tools.assert_not_called()
            network.assert_not_called()

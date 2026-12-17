"""Hosted genuine gain remux and honest dry counterexample on a parked child."""
from hashlib import sha256
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline.db import Conflict, Store
from cutline.v3 import private_gain_media as media
from cutline.v3.assets import AssetStore
from cutline.v3.execution import digest_json
from cutline.v3.hard_cut_final_waveform import observe_private_waveform
from cutline.v3.integration import capacity_snapshot
from cutline.v3.media_probe import MediaError
from cutline.v3.private_claimed_export import reopen_private_claimed_export
from cutline.v3.private_gain_revision import compile_private_gain_execution
from cutline.v3.private_gain_vault import (enroll_private_gain_vault, existing_private_gain_assets,
                                           existing_private_gain_directory)
from cutline.v3.store import V3Store
from test_v3_private_gain_admission import _SCOPE, _parent


@unittest.skipUnless(all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native media toolchain")
class PrivateGainMediaHostedTests(unittest.TestCase):
    def test_native_gain_preserves_parent_media_and_dry_aac_cannot_leave_verified_spool(self):
        with TemporaryDirectory() as name, patch("socket.socket", side_effect=AssertionError(
                "No network in the private gain render")) as network:
            root = Path(name)
            legacy = Store(root / "prior", allow_legacy_key=False)
            native = V3Store(legacy, _SCOPE, private_narrated_worker=True)
            parent, verify, receipt = _parent(root, native)
            old_run, old_assets = native.get_run(parent), native.completed_assets(parent)
            access = AssetStore(native)
            pins = {name: access.get(old_assets[name]) for name in ("_render", "_captions", "voice")}
            prior_media = {key: access.path(asset, verify=True).read_bytes() for key, asset in pins.items()}

            enroll_private_gain_vault(legacy)
            admitting = V3Store(legacy, _SCOPE, initialize=False, private_gain_admission=True)
            revision = compile_private_gain_execution(parent_run_id=parent, parent_verify_attempt_id=verify,
                parent_receipt_sha256=digest_json(receipt), asset_store=existing_private_gain_assets(admitting))
            child = admitting.create(revision, request_id="native-verified-gain-media")
            reopened = Store(legacy.root, allow_legacy_key=False, require_existing=True)
            gain = V3Store(reopened, _SCOPE, initialize=False, private_gain_admission=True)
            scoped = existing_private_gain_assets(gain)
            ordinary = AssetStore(V3Store(reopened, _SCOPE, initialize=False))
            saved_child, capacity = gain.get_run(child), capacity_snapshot(reopened)
            work = existing_private_gain_directory(scoped.root, "work")
            baseline_work = sorted(work.iterdir())

            with patch("cutline.v3.speech_media.synthesize_pinned_fixture",
                       side_effect=AssertionError("No new narration")) as no_tts:
                for store, candidate in ((ordinary, child), (scoped, str(uuid4())), (scoped, parent)):
                    with self.assertRaises(Conflict), media.open_verified_private_gain_media(
                            asset_store=store, run_id=candidate):
                        self.fail("Untrusted source opened the verified gain spool")
                # An actual opted-in store does not authorize substituted
                # asset paths on its facade, even if the parked run matches.
                with patch.object(scoped, "directory", root), self.assertRaises(Conflict):
                    with media.open_verified_private_gain_media(asset_store=scoped, run_id=child):
                        self.fail("A rebound asset directory opened the verified gain spool")
                with self.assertRaises(MediaError) as cancelled, media.open_verified_private_gain_media(
                        asset_store=scoped, run_id=child, cancelled=lambda: True):
                    self.fail("Cancelled run opened the verified gain spool")
                self.assertEqual(cancelled.exception.code, "MEDIA_CANCELLED")

                with media.open_verified_private_gain_media(asset_store=scoped, run_id=child) as verified:
                    wire = verified.candidate.read_bytes()
                    self.assertEqual((sha256(wire).hexdigest(), len(wire)),
                                     (verified.candidate_seal.sha256, verified.candidate_seal.size_bytes))
                    self.assertNotEqual(wire, prior_media["_render"])
                    self.assertEqual(verified.execution_sha256, revision.digest)
                    self.assertEqual(verified.parent_receipt_sha256, digest_json(receipt))
                    self.assertEqual(verified.video_frames, receipt["measurements"]["video_frames"])
                    self.assertEqual(verified.program_samples, verified.video_frames * 1600)
                    self.assertEqual(verified.caption_revision_id, pins["_captions"].revision_id)
                    self.assertEqual(verified.caption_sha256, sha256(prior_media["_captions"]).hexdigest())
                    self.assertEqual(verified.facts.outcome, "gain_verified")
                    self.assertEqual(verified.facts.original_pcm_sha256, receipt["measurements"]["reference_pcm_sha256"])
                    self.assertNotEqual(verified.facts.original_pcm_sha256, verified.facts.adjusted_pcm_sha256)
                    genuine = (verified.candidate_seal, verified.video_frame_sequence_sha256, verified.facts)
                    self.assertEqual(gain.get_run(child), saved_child)
                self.assertFalse(verified.candidate.exists())

                # Substitute the actual independently reassembled original PCM
                # only as the AAC encoder input. The real mux, copied video, AAC
                # decoder, clock, and normal Verify run without substitution.
                # The old same-shape verifier still passes these dry bytes.
                prepare, write, observe = media._prepare_pcm, media._write_program_wav, media.observe_private_narration_gain
                unattenuated, dry = [], []

                def capture_original(*args):
                    result = prepare(*args)
                    unattenuated.append(result[0])
                    return result

                def write_dry(directory, adjusted, runner):
                    self.assertNotEqual(adjusted.pcm_sha256, unattenuated[0].pcm_sha256)
                    return write(directory, unattenuated[0], runner)

                def observe_dry(original, adjusted, decoded, **kwargs):
                    clock, live = kwargs["audio_clock"], kwargs["live"]
                    self.assertEqual((clock.audio_first_sample, clock.audio_clock), (0, "continuous"))
                    shape = observe_private_waveform(adjusted.pcm_s16le, decoded,
                        reference_pcm_sha256=adjusted.pcm_sha256, audio_clock=clock,
                        planned_samples=original.samples_per_channel, policy="external_narration", live=live)
                    self.assertEqual(shape.outcome, "pinned_waveform_verified", shape.reason)
                    facts = observe(original, adjusted, decoded, **kwargs)
                    dry.append(facts)
                    return facts

                with patch.object(media, "_prepare_pcm", side_effect=capture_original), patch.object(
                        media, "_write_program_wav", side_effect=write_dry), patch.object(
                        media, "observe_private_narration_gain", side_effect=observe_dry):
                    with self.assertRaises(MediaError) as rejected, media.open_verified_private_gain_media(
                            asset_store=scoped, run_id=child):
                        self.fail("Dry AAC opened a verified gain spool")
                self.assertEqual(rejected.exception.code, "FINAL_GAIN_UNVERIFIED")
                self.assertEqual([(item.outcome, item.reason) for item in dry], [("mismatch", "channel_gain_mismatch")])
                self.assertTrue(all(gained < original for gained, original in
                                    zip(genuine[2].decoded_energy, dry[0].decoded_energy, strict=True)))
                # Corrupt the parked child immediately after the real exact
                # parent recompile, during the final pre-yield check. A prior
                # child snapshot or cached media evidence cannot lend bytes.
                real_compile = media.compile_private_gain_execution
                recompiles = []

                def changed_in_gap(**kwargs):
                    checked = real_compile(**kwargs)
                    recompiles.append(checked.digest)
                    if len(recompiles) == 2:
                        with reopened.tx() as cx:
                            cx.execute("UPDATE v3_nodes SET generation=1 WHERE run_id=? AND node_id='render:gain'",
                                       (child,))
                    return checked

                try:
                    with patch.object(media, "compile_private_gain_execution", side_effect=changed_in_gap):
                        with self.assertRaisesRegex(Conflict, "parked private gain"), media.open_verified_private_gain_media(
                                asset_store=scoped, run_id=child):
                            self.fail("A child changed during the final parent read obtained a scratch lease")
                    self.assertEqual(recompiles, [revision.digest, revision.digest])
                finally:
                    with reopened.tx() as cx:
                        cx.execute("UPDATE v3_nodes SET generation=0 WHERE run_id=? AND node_id='render:gain'",
                                   (child,))
                no_tts.assert_not_called()

            self.assertEqual(sorted(work.iterdir()), baseline_work)
            self.assertEqual(gain.get_run(child), saved_child)
            self.assertIsNone(gain.claim_next(child))
            self.assertEqual(gain.completed_assets(child), {})
            self.assertEqual(capacity_snapshot(reopened), capacity)
            self.assertEqual(native.get_run(parent), old_run)
            self.assertEqual(native.completed_assets(parent), old_assets)
            self.assertEqual(reopen_private_claimed_export(native, parent, verify), receipt)
            self.assertEqual({key: access.path(asset, verify=True).read_bytes() for key, asset in pins.items()},
                             prior_media)
            with reopened.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            network.assert_not_called()

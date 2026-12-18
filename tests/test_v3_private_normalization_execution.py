"""Hosted private normalization: actual exact Render, AAC and independent Verify."""
import math
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from cutline.db import Conflict, Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import digest_json
from cutline.v3.media_probe import MediaError
from cutline.v3.private_gain_execution import (
    reopen_private_gain_execution, reopen_private_normalization_execution,
)
from cutline.v3.private_gain_execution_revision import compile_private_normalization_revision
from cutline.v3.private_gain_revision import compile_private_gain_execution
from cutline.v3.private_gain_vault import enroll_private_gain_vault, existing_private_gain_assets
from cutline.v3.private_gain_worker import PrivateGainWorker
from cutline.v3.private_normalization_media import _parsed_integrated
from cutline.v3.speech_media import _fixture_take
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from test_v3_private_gain_admission import _parent, _SCOPE


class PrivateNormalizationMeterTests(unittest.TestCase):
    def test_clock_and_scope_bind_the_integrated_sample(self):
        def block(i, pts, value):
            return f"frame:{i} pts:{pts} pts_time:0\nlavfi.r128.I={value}\n".encode("ascii")

        base = b"".join(block(i, i * 4800, "-18.037") for i in range(4))
        self.assertEqual(_parsed_integrated(base, 4, False), -18_037)
        self.assertEqual(_parsed_integrated(base + block(4, 19_200, "-30.000"), 4, True), -18_037)
        for damaged in (base + block(4, 19_200, "-18.000"), base.replace(b"pts:9600", b"pts:9601"),
                        base + b"lavfi.r128.I=-18.000\n", base.replace(b"-18.037", b"-71.000")):
            with self.subTest(damaged=damaged), self.assertRaises(MediaError):
                _parsed_integrated(damaged, 4, False)


def _calibration_source(peak):
    # Replace ONLY the offline fixture producer's scratch output, BEFORE
    # its normal measurements and hashes. Keep the actual Flite fixture
    # duration. This is a synthetic calibration waveform, not a voice claim.
    def make(utterance, directory, runner, *, file_limit):
        take, status = _fixture_take(utterance, directory, runner, file_limit=file_limit)
        if status != "complete":
            return take, status
        with wave.open(str(take), "rb") as native:
            count, rate = native.getnframes(), native.getframerate()
        calibration = bytearray(count * 2)
        for i in range(count):
            fade = min(1.0, i / 800, (count - 1 - i) / 800)
            ease = (1.0 - 0.04 * (1.0 + math.sin(i * 2 * math.pi / (rate / 2))))
            sample = round(peak * fade * ease * math.sin(i * 2 * math.pi * 1000 / rate))
            struct.pack_into("<h", calibration, i * 2, sample)
        with wave.open(str(take), "wb") as stream:
            stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            stream.writeframes(calibration)
        return take, status
    return make


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native tools")
class PrivateNormalizationHostedTests(unittest.TestCase):
    def test_owned_program_normalization_produces_verified_new_private_revision(self):
        # A loud fixture must attenuate; its genuine source/compiled bytes,
        # dedicated worker output and actual AAC are all independently read.
        with TemporaryDirectory() as name, patch("socket.socket", side_effect=AssertionError(
                "No network in normalization")) as network:
            root = Path(name)
            legacy = Store(root / "private", allow_legacy_key=False)
            parent_store = V3Store(legacy, _SCOPE, private_narrated_worker=True)
            with patch("cutline.v3.speech_media._fixture_take", side_effect=_calibration_source(11_000)):
                parent, verify, receipt = _parent(root, parent_store)
            parent_pins = parent_store.completed_assets(parent)
            parent_assets = AssetStore(parent_store)
            prior = {key: parent_assets.get(parent_pins[key]) for key in ("_render", "_captions", "voice")}
            with self.assertRaises(Conflict):
                V3Store(legacy, _SCOPE, initialize=False, private_normalization=True)
            enroll_private_gain_vault(legacy)
            parked_store = V3Store(legacy, _SCOPE, initialize=False, private_gain_admission=True)
            parked = parked_store.create(compile_private_gain_execution(parent_run_id=parent,
                parent_verify_attempt_id=verify, parent_receipt_sha256=digest_json(receipt),
                asset_store=existing_private_gain_assets(parked_store)), request_id="normalize-parked-original")
            ordinary = V3Store(legacy, _SCOPE, initialize=False)
            fixed = V3Store(legacy, _SCOPE, initialize=False, private_gain_execution=True)
            store = V3Store(legacy, _SCOPE, initialize=False, private_normalization=True)
            with self.assertRaises(Conflict):
                compile_private_normalization_revision(parked, execution_store=fixed)
            with self.assertRaises(Conflict):
                V3Store(legacy, _SCOPE, initialize=False, private_normalization=True, private_gain_execution=True)
            compiled = compile_private_normalization_revision(parked, execution_store=store)
            for other in (ordinary, fixed, parked_store):
                with self.assertRaises(Conflict):
                    other.create(compiled, request_id="wrong-normalization-scope")
            run = store.create(compiled, request_id="normalize-local-original")
            self.assertIsNone(ordinary.get_run(run))
            self.assertIsNone(fixed.get_run(run))
            worker = PrivateGainWorker(store)
            self.assertFalse(Worker(store, handlers=worker.handlers).tick(run))
            with patch("cutline.v3.speech_media.synthesize_pinned_fixture",
                       side_effect=AssertionError("No new speech in normalization")) as speech:
                self.assertTrue(worker.tick(run))
                self.assertEqual(set(store.completed_assets(run)), {"_render"}, store.get_run(run))
                with self.assertRaises(Conflict):
                    reopen_private_normalization_execution(store, run)
                media = worker.assets.get(store.completed_assets(run)["_render"])
                self.assertNotEqual(media.sha256, prior["_render"].sha256)
                self.assertTrue(worker.tick(run))
                self.assertEqual(store.get_run(run)["state"], "review", store.get_run(run))
                speech.assert_not_called()

            restarted = V3Store(Store(legacy.root, allow_legacy_key=False, require_existing=True),
                                _SCOPE, initialize=False, private_normalization=True)
            result = reopen_private_normalization_execution(restarted, run)
            observed = result["measurements"]
            trial = observed["normalization"]
            self.assertEqual(observed["outcome"], "normalization_verified")
            self.assertEqual(observed["waveform"]["outcome"], "gain_verified")
            self.assertTrue(16_423 <= trial["gain_q15"] < 32_768, trial)
            self.assertEqual(observed["program_samples"], trial["pre_encode_pcm_levels"]["samples_per_channel"])
            self.assertLess(trial["pre_encode_pcm_levels"]["integrated_milli_lufs"],
                            trial["source_pcm_levels"]["integrated_milli_lufs"])
            self.assertLessEqual(max(observed["committed_aac_levels"]["true_peak_milli_full_scale"]), 890)
            self.assertEqual(result["render"]["asset_revision_id"], media.revision_id)
            self.assertNotEqual(result["attempt_id"], result["render"]["attempt_id"])
            self.assertEqual(result["caption"]["asset_revision_id"], prior["_captions"].revision_id)
            self.assertEqual(result["parent_receipt_sha256"], digest_json(receipt))
            self.assertFalse(result["publication_authorized"])
            self.assertEqual(result["creative_verdict"], "not_assessed")
            with self.assertRaises(Conflict):
                reopen_private_gain_execution(restarted, run)
            self.assertEqual(parent_store.completed_assets(parent), parent_pins)
            for artifact in prior.values():
                parent_assets.path(artifact, verify=True)
            with restarted.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT COUNT(*) FROM budget_records").fetchone()[0], 0)
                self.assertEqual(cx.execute("SELECT COUNT(*) FROM v3_spend_reservations").fetchone()[0], 0)
            network.assert_not_called()

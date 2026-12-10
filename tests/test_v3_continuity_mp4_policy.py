"""A real tiny MP4 in the scoped store is not an approved conditioning image.

Reuses the accepted seven-shot selector unchanged. No live footage, identity
assessment, provider dispatch or execution admission occurs in this regression.
"""
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.continuity import ContinuityService
from cutline.v3.execution import canonical, compile_execution
from cutline.v3.media_probe import probe_video, sha256_file
from cutline.v3.provider_adapters import ProviderIdentity
from cutline.v3.registry import documented_profiles, offline_profiles
from cutline.v3.render import generate_motion_fixture
from cutline.v3.store import V3Store
import test_v3_continuity as selector

SPEC_PATH = Path(__file__).parent / "fixtures" / "v3_continuity" / "mp4_policy_probe_v1.json"
SPEC = json.loads(SPEC_PATH.read_text())


class MP4ReferencePolicyTests(unittest.TestCase):
    image = selector.ContinuityTests.image
    review = selector.ContinuityTests.review
    populate = selector.ContinuityTests.populate
    bind = selector.ContinuityTests.bind
    assertCode = selector.ContinuityTests.assertCode

    def setUp(self):
        guard = patch("socket.socket", side_effect=AssertionError("No network in MP4 policy probe"))
        guard.start()
        self.addCleanup(guard.stop)
        selector.ContinuityTests.setUp(self)

    def assets_snapshot(self):
        with self.store.tx(False) as cx:
            return [tuple(row) for row in cx.execute("SELECT * FROM v3_assets ORDER BY revision_id")]

    def no_exposure(self):
        with self.store.tx(False) as cx:
            tables = {row[0] for row in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            counts = {}
            for table in ("v3_runs", "v3_attempts", "v3_spend_reservations", "budget_records", "account_suggestion_spend"):
                self.assertIn(table, tables)
                counts[table] = cx.execute("SELECT count(*) FROM " + table).fetchone()[0]
            # Do not instantiate a transport/ledger merely to create optional
            # provider tables. Absent tables cannot contain attempts or receipts.
            for table in ("v3_provider_attempts", "v3_provider_events"):
                counts[table] = cx.execute("SELECT count(*) FROM " + table).fetchone()[0] if table in tables else 0
        self.assertTrue(all(value == 0 for value in counts.values()), counts)
        return counts

    def test_mp4_ingestion_cannot_replace_approved_reference_or_unlock_conditioning(self):
        self.assertTrue(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")), "Real local media tools required, not an optional successful skip")
        self.populate()
        bound = self.bind()  # Accepted seven-shot selector is not rewritten.
        binding_path = self.assets.path(bound.asset, verify=True)
        original_bytes = binding_path.read_bytes()
        original_digest = sha256_file(binding_path)
        self.assertEqual(original_digest, bound.asset.sha256)
        self.assertEqual(bound.document["scope"], self.scope.to_dict())
        self.no_exposure()

        shot = SPEC["shot"]
        profile = offline_profiles()[shot["generation"]["capability_id"]]
        self.assertEqual(profile.provider, "fixture")
        self.assertEqual(shot["generation"]["mode"], "text_to_video")
        self.assertEqual(shot["generation"]["reference_asset_ids"], [])
        source = self.root / "three-second-policy-probe.mp4"
        metadata = generate_motion_fixture(shot, source, fps=SPEC["source_fps"], native_audio=SPEC["native_audio"])
        measured = probe_video(source)
        self.assertEqual((measured["width"], measured["height"]), (720, 1280))
        self.assertEqual((measured["fps_num"], measured["fps_den"], measured["frame_count"]), (24, 1, SPEC["expected_source_frames"]))
        self.assertEqual(measured["native_audio_streams"], 0)
        duration = Fraction(measured["frame_count"] * measured["fps_den"], measured["fps_num"])
        self.assertEqual(duration, SPEC["expected_duration_seconds"])
        self.assertLessEqual(duration, 3)
        self.assertEqual(metadata["fixture"], "moving_testsrc2")
        self.assertTrue(all(metadata[key] == value for key, value in measured.items()))
        before_ingestion = self.assets_snapshot()
        media = self.assets.ingest(source, asset_id="mp4_policy_probe", kind="video", metadata=metadata, provenance="synthetic_offline")
        self.assertEqual((media.kind, media.provenance), ("video", "synthetic_offline"))
        self.assertEqual(media.sha256, sha256_file(source))
        self.assertEqual(media.size_bytes, source.stat().st_size)
        self.assertEqual(self.assets.path(media, verify=True).read_bytes(), source.read_bytes())
        after_ingestion = self.assets_snapshot()
        self.assertEqual(len(after_ingestion), len(before_ingestion) + 1)
        self.assertTrue(all(row in after_ingestion for row in before_ingestion))

        # Even otherwise explicit local reviewer authority cannot approve a
        # video as an image. This must fail at the real reference-media policy.
        _, approved = self.service._load(self.approvals["alice_and_cup"].revision_id, "reference")
        self.assertCode(SPEC["expected_review_hold"], lambda: self.service.review_reference(
            self.bible.revision_id, media.revision_id, principal=self.principal,
            decision="approved", rights_basis="owner_attested", statement="Synthetic calibration clip; not a portrait or rights claim.",
            evidence_revisions=(self.evidence.revision_id,), subjects=approved["subjects"]))
        self.assertEqual(self.assets_snapshot(), after_ingestion, "Failed approval cannot publish or replace a reference/binding")
        reopened = ContinuityService(V3Store(Store(self.legacy.root, require_existing=True), self.scope))
        validated = reopened.revalidate(bound.asset.revision_id)
        self.assertEqual(validated.asset, bound.asset)
        self.assertEqual(validated.document_json, bound.document_json)
        self.assertEqual(binding_path.read_bytes(), original_bytes)
        self.assertEqual(sha256_file(binding_path), original_digest)

        identity = ProviderIdentity(self.scope, "fixture-run", "fixture-execution", "video:shot_0",
                                    "fixture-attempt", "fixture-key-version", "fixture-provider-account")
        self.assertCode(SPEC["expected_provider_hold"], lambda: reopened.prepare_provider_request(
            bound.asset.revision_id, shot_id="shot_0", identity=identity))
        compilation = compile_execution(canonical(validated.manifest), capabilities=documented_profiles(), scope=self.scope)
        self.assertFalse(compilation.valid)
        self.assertIsNone(compilation.revision)
        self.assertEqual({issue.code for issue in compilation.issues}, {SPEC["expected_compile_hold"]})
        self.assertIs(validated.document["conditioning_executable"], False)
        self.assertIs(validated.document["dispatch_authorized"], False)
        self.assertEqual(self.assets_snapshot(), after_ingestion)
        counts = self.no_exposure()
        print("MP4_POLICY_PROBE " + json.dumps({
            "fixture_sha256": hashlib.sha256(SPEC_PATH.read_bytes()).hexdigest(),
            "source_sha256": media.sha256, "source_size_bytes": media.size_bytes,
            "measured": measured, "binding_sha256_unchanged": original_digest,
            "holds": [SPEC["expected_review_hold"], SPEC["expected_provider_hold"], SPEC["expected_compile_hold"]],
            "counts": counts, "provenance": SPEC["provenance"],
        }, sort_keys=True))

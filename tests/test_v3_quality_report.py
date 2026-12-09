"""Report contract regressions. Evidence objects simulate trusted review records."""
from dataclasses import replace
import json
import unittest

from cutline.v3.quality_report import (
    DIMENSIONS, RUBRIC, SCHEMA, Evidence, ReviewContext, assess,
)

ARTIFACT = "a" * 64
MANIFEST = "b" * 64
FRAMES = 720


def evidence(id, kind, start=0, end=FRAMES, claim=None, status=None):
    return Evidence(id, ARTIFACT, kind, start, end, claim, status)


def context(**changes):
    ctx = ReviewContext(
        ARTIFACT, MANIFEST, FRAMES, "human", "reviewer-1", "manual-v1", "pass",
        True, True, True, True, False, True,
        evidence=(evidence("play", "full_playback"), evidence("audio", "audio_playback"),
                  evidence("captions", "caption_comparison")),
    )
    return replace(ctx, **changes)


def report(ctx):
    rows = []
    for d in DIMENSIONS:
        applies = d in ctx.applicable
        refs = [e.id for e in ctx.evidence] if applies else []
        rows.append(dict(dimension=d, status="pass" if applies else "not_applicable",
                         score=5 if applies else None, critical=False,
                         reason="Fixture reviewer recorded evidence." if applies else "Not required by the brief.",
                         evidence=refs))
    return dict(schema=SCHEMA, rubric=RUBRIC, artifact_sha256=ctx.artifact_sha256,
                manifest_sha256=ctx.manifest_sha256, dimensions=rows)


def check(ctx, data=None):
    return assess(json.dumps(report(ctx) if data is None else data), ctx)


def row(data, dimension):
    return next(x for x in data["dimensions"] if x["dimension"] == dimension)


class QualityReportTests(unittest.TestCase):
    def test_human_quality_acceptance_requires_complete_evidence(self):
        ctx = context()
        result = check(ctx)
        self.assertTrue(result.quality_accepted)
        self.assertEqual(result.creative_status, "pass")
        self.assertEqual(result.artifact_sha256, ARTIFACT)
        self.assertEqual(result.manifest_sha256, MANIFEST)
        self.assertEqual(result.reviewer_id, "reviewer-1")
        self.assertEqual(result.rubric, RUBRIC)

    def test_technical_pass_cannot_hide_creative_failure(self):
        ctx = context()
        data = report(ctx)
        row(data, "object_quality").update(status="fail", score=1, critical=True)
        result = check(ctx, data)
        self.assertFalse(result.quality_accepted)
        self.assertEqual(result.creative_status, "fail")
        self.assertEqual(result.technical_status, "pass")

    def test_technical_failure_or_uncertainty_prevents_acceptance(self):
        for status in ("fail", "inconclusive"):
            with self.subTest(status=status):
                result = check(context(technical_status=status))
                self.assertEqual(result.creative_status, "pass")
                self.assertFalse(result.quality_accepted)

    def test_automated_reviewer_cannot_certify_human_acceptance(self):
        ctx = context(reviewer_kind="automated")
        result = check(ctx)
        self.assertFalse(result.quality_accepted)
        self.assertEqual(result.creative_status, "inconclusive")
        self.assertIn("HUMAN_REVIEW_REQUIRED", {d.gate_reason for d in result.dimensions})
        data = report(ctx)
        row(data, "motion_intent").update(status="fail", score=2)
        self.assertEqual(check(ctx, data).creative_status, "fail")

    def test_sparse_temporal_sample_cannot_certify_motion(self):
        ctx = context(evidence=(evidence("sample", "temporal_segment", 30, 31),))
        result = check(ctx)
        self.assertEqual(result.creative_status, "inconclusive")
        self.assertIn("FULL_PLAYBACK_REQUIRED", {d.gate_reason for d in result.dimensions})

    def test_missing_audio_or_captions_cannot_be_pass(self):
        ctx = context(evidence=(evidence("play", "full_playback"),))
        result = check(ctx)
        self.assertFalse(result.quality_accepted)
        self.assertIn("AUDIO_PLAYBACK_REQUIRED", {d.gate_reason for d in result.dimensions})
        self.assertIn("CAPTION_COMPARISON_REQUIRED", {d.gate_reason for d in result.dimensions})

    def test_intentional_silence_and_no_caption_tracks(self):
        ctx = context(narrated=False, captions=False, continuity_required=False,
                      object_quality_required=False)
        result = check(ctx)
        self.assertTrue(result.quality_accepted)
        for d in ("speech_intelligibility", "audio_visual_fit", "caption_accuracy", "continuity"):
            self.assertEqual(next(x.status for x in result.dimensions if x.dimension == d), "not_applicable")
        self.assertEqual(next(x.status for x in result.dimensions if x.dimension == "sound_intent"), "pass")

    def test_quiet_long_take_does_not_require_motion_threshold(self):
        ctx = context(narrated=False, captions=False)
        data = report(ctx)
        row(data, "motion_intent")["reason"] = "Still composition and sparse deliberate motion match the brief."
        self.assertTrue(check(ctx, data).quality_accepted)

    def test_missing_claim_review_and_incomplete_source_map_block_factual_pass(self):
        for ctx in (context(nonfiction=True, claim_ids=("claim-1",)),
                    context(nonfiction=True, source_map_complete=False)):
            with self.subTest(ctx=ctx):
                result = check(ctx)
                self.assertFalse(result.quality_accepted)
                self.assertEqual(next(x.status for x in result.dimensions
                                      if x.dimension == "factual_support"), "inconclusive")

    def test_known_false_claim_overrides_pass_even_if_not_cited(self):
        base = context()
        ctx = replace(base, nonfiction=True, claim_ids=("claim-1",),
                      evidence=base.evidence + (
                          evidence("false-claim", "source_review", claim="claim-1", status="fail"),
                          evidence("other-review", "source_review", claim="claim-1", status="pass")))
        data = report(ctx)
        row(data, "factual_support")["evidence"].remove("false-claim")
        result = check(ctx, data)
        fact = next(x for x in result.dimensions if x.dimension == "factual_support")
        self.assertEqual(fact.status, "fail")
        self.assertTrue(fact.critical)
        self.assertIn("false-claim", fact.evidence)
        self.assertFalse(result.quality_accepted)

    def test_all_source_claims_need_cited_positive_review(self):
        base = context()
        ctx = replace(base, nonfiction=True, claim_ids=("c1", "c2"), evidence=base.evidence + (
            evidence("s1", "source_review", claim="c1", status="pass"),
            evidence("s2", "source_review", claim="c2", status="pass")))
        self.assertTrue(check(ctx).quality_accepted)
        data = report(ctx)
        row(data, "factual_support")["evidence"].remove("s2")
        self.assertFalse(check(ctx, data).quality_accepted)

    def test_stale_hash_or_rubric_blocks_assessment(self):
        ctx = context()
        for field, value in (("artifact_sha256", "c" * 64), ("manifest_sha256", "d" * 64),
                             ("rubric", "future")):
            data = report(ctx)
            data[field] = value
            self.assertEqual(check(ctx, data).error, "UNSUPPORTED_OR_STALE_REPORT")

    def test_invalid_rows_fail_closed(self):
        ctx = context()
        mutations = (
            lambda d: d["dimensions"].pop(),
            lambda d: d["dimensions"].__setitem__(1, d["dimensions"][0]),
            lambda d: row(d, "pacing").update(score=True),
            lambda d: row(d, "pacing").update(score=3),
            lambda d: row(d, "pacing").update(critical=True),
            lambda d: row(d, "pacing").update(reason="   "),
            lambda d: row(d, "pacing").update(reason="bad\u202e"),
            lambda d: row(d, "pacing").update(evidence=["unknown"]),
            lambda d: row(d, "pacing").update(evidence=["play", "play"]),
            lambda d: row(d, "pacing").update(status="not_applicable", score=None, evidence=[]),
            lambda d: row(d, "pacing").update(status="fail", score=5),
            lambda d: d.update(reviewer_kind="human"),
        )
        for mutate in mutations:
            data = report(ctx)
            mutate(data)
            result = check(ctx, data)
            self.assertEqual(result.error, "INVALID_ASSESSMENT")
            self.assertFalse(result.quality_accepted)

    def test_bad_json_and_unavailable_review(self):
        ctx = context()
        for payload in ('{"x":1,"x":2}', '{"x":NaN}', '{"x":1e999}', '[]',
                        '{"x":"\\ud800"}', "[" * 1500 + "]" * 1500,
                        "x" * 32769, b"\xff"):
            with self.subTest(payload=str(payload)[:30]):
                self.assertEqual(assess(payload, ctx).error, "INVALID_ASSESSMENT")
        self.assertEqual(assess(None, ctx).error, "ASSESSMENT_UNAVAILABLE")

    def test_invalid_trusted_evidence_rejected(self):
        base = context()
        for item in (replace(evidence("x", "full_playback"), artifact_sha256="c" * 64),
                     evidence("x", "full_playback", 0, FRAMES + 1),
                     evidence("x", "full_playback", True, FRAMES),
                     evidence("x", "source_review", claim="not-in-map", status="pass")):
            with self.subTest(item=item), self.assertRaises(ValueError):
                replace(base, evidence=base.evidence + (item,))

    def test_inconclusive_is_not_hidden_by_other_scores(self):
        ctx = context()
        data = report(ctx)
        row(data, "temporal_stability").update(status="inconclusive", score=None, evidence=[])
        self.assertEqual(check(ctx, data).creative_status, "inconclusive")

from dataclasses import replace
import unittest
from pathlib import Path
import subprocess
import tempfile

from cutline.v3.calibration import Case, Vote, Observation, summarize, temporal_coverage


def case(name, genre="science", defect="frozen"):
    return Case(name, genre, defect, ("a" * 64,) * 8)


def votes(status):
    return (Vote("r1", status, "Fixture vote"), Vote("r2", status, "Fixture vote"))


class CalibrationTests(unittest.TestCase):
    def test_denominator_keeps_missing_excluded_and_uncertain(self):
        a, b, c, d, e, f = (case(x) for x in "abcdef")
        report = summarize((a, b, c, d, e, f), (
            Observation(a, "pass", votes("fail")),
            Observation(b, "fail", votes("pass")),
            Observation(c, "inconclusive", votes("fail")),
            Observation(d, exclusion_reason="Fixture decoder failed"),
            Observation(e, None, votes("pass")),
        ))
        t = report["totals"]
        self.assertEqual(t["planned"], 6)
        self.assertEqual(t["false_pass"], 1)
        self.assertEqual(t["false_failure"], 1)
        self.assertEqual(t["decisive_comparison"], 2)
        self.assertEqual(t["human_decisive"], 4)
        self.assertEqual(t["critic_inconclusive"], 1)
        self.assertEqual(t["critic_unavailable"], 3)
        self.assertEqual(t["missing"], 1)
        self.assertEqual(t["excluded"], 1)
        self.assertEqual(len(report["attempts"]), 6)
        self.assertEqual(report["groups"]["defect"]["frozen"]["planned"], 6)

    def test_disagreement_is_unresolved_until_distinct_adjudicator(self):
        c = case("a")
        v = (Vote("r1", "pass", "Fixture"), Vote("r2", "fail", "Fixture"))
        o = Observation(c, "pass", v)
        self.assertEqual(summarize([c], [o])["attempts"][0]["human"], "unresolved")
        self.assertEqual(summarize([c], [o])["totals"]["disagreement"], 1)
        resolved = replace(o, adjudication=Vote("r3", "fail", "Fixture adjudication"))
        self.assertEqual(summarize([c], [resolved])["totals"]["false_pass"], 1)
        with self.assertRaises(ValueError):
            replace(o, adjudication=Vote("r1", "pass", "Not independent"))

    def test_single_review_never_supplies_decisive_human_label(self):
        c = case("a")
        o = Observation(c, "pass", (Vote("r1", "pass", "Fixture"),))
        self.assertEqual(summarize([c], [o])["totals"]["human_unresolved"], 1)

    def test_stale_duplicate_unknown_and_exclusion_rejected(self):
        c = case("a")
        o = Observation(c, "pass", votes("pass"))
        stale = replace(c, pins=("b" * 64,) * 8)
        for plan, observations in (([c, c], []), ([c], [o, o]),
                                   ([c], [Observation(stale)]),
                                   ([c], [Observation(case("other"))])):
            with self.subTest(plan=plan, observations=observations), self.assertRaises(ValueError):
                summarize(plan, observations)
        with self.assertRaises(ValueError):
            Observation(c, "pass", exclusion_reason="Would hide result")
        with self.assertRaises(ValueError):
            Observation(c, votes=(Vote("r1", "pass", "Fixture"),) * 2)

    def test_transient_blind_spot(self):
        sparse = temporal_coverage(90, (0, 30, 60), 15, 18)
        complete = temporal_coverage(90, range(90), 15, 18)
        self.assertEqual(sparse["defect_observed"], 0)
        self.assertEqual(complete["defect_observed"], 3)
        for indices in ((0, 0), (90,), (True,)):
            with self.assertRaises(ValueError):
                temporal_coverage(90, indices, 15, 18)

    def test_decoded_transient_fixture_exposes_sparse_sampling_gap(self):
        # Real, lossless synthetic video: a three-frame flash at 0.5 seconds.
        # Inspect decoded pixels rather than assuming the injected defect exists.
        with tempfile.TemporaryDirectory() as directory:
            clip = Path(directory) / "flash.mkv"
            subprocess.run([
                "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                "color=c=black:s=64x64:r=30:d=3", "-vf",
                "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(n,15,17)'",
                "-c:v", "ffv1", "-threads", "1", str(clip),
            ], check=True, timeout=20)
            pixels = subprocess.run([
                "ffmpeg", "-v", "error", "-nostdin", "-i", str(clip),
                "-f", "rawvideo", "-pix_fmt", "gray", "-threads", "1", "pipe:1",
            ], capture_output=True, check=True, timeout=20).stdout
        stride = 64 * 64
        self.assertEqual(len(pixels), 90 * stride)
        bright = [i for i in range(90) if pixels[i * stride + 32 * 64 + 32] > 200]
        self.assertEqual(bright, [15, 16, 17])
        sparse = tuple(range(0, 90, 30))
        self.assertTrue(all(i not in bright for i in sparse))
        self.assertEqual(temporal_coverage(90, sparse, 15, 18)["defect_observed"], 0)
        self.assertEqual(temporal_coverage(90, range(90), 15, 18)["defect_observed"], 3)

"""Test-only #94 accounting inventory: no model outputs or human ratings."""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import unittest

from cutline.v3.calibration import Case, Observation, PIN_COUNT, summarize

ROOT = Path(__file__).resolve().parent / "fixtures" / "v3_director"
CORPUS_SHA = "2872fc4551e06734839894f4efb740ee4d5761256b3194e7a01e7e6b7e0df488"
BASELINE_SHA = "b7a977436a77207cb5507d7191a715d76a8f23f2a750db84c4f0c3cce969d482"
GROUPS = {
    "science/explainer": "science_explainer",
    "suspense": "suspense",
    "recurring-subject narrative": "recurring_narrative",
    "multi-location documentary/history": "documentary_history",
    "product/ad": "product_ad",
    "intentional silence": "intentional_silence",
}
UNSUPPORTED = "unsupported_by_archived_contract"
PARTIAL = "partial_required_visible_reconstruction_label"
COMPARABLE = "core_brief_comparable"
WHY = "Mock accounting input only: the historical control did not match the brief contract."


def load_pin(test, name, expected):
    path = ROOT / name
    test.assertTrue(path.is_file())
    test.assertLess(path.stat().st_size, 256 * 1024)
    contents = path.read_bytes()
    test.assertEqual(sha256(contents).hexdigest(), expected)
    value = json.loads(contents)
    test.assertIs(type(value), dict)
    return value


class CalibrationFrozenInventoryTests(unittest.TestCase):
    def inventory(self):
        corpus = load_pin(self, "corpus.json", CORPUS_SHA)
        historical = load_pin(self, "qa74-offline-baseline-v1.json", BASELINE_SHA)
        self.assertEqual(historical["corpus_sha256"], CORPUS_SHA)
        source = corpus["cases"]
        rows = historical["cases"]
        ids = [c["id"] for c in source]
        self.assertEqual(len(ids), 12)
        self.assertEqual(len(set(ids)), len(ids))
        self.assertEqual(ids, [r["id"] for r in rows])
        self.assertEqual(Counter(c["group"] for c in source), {group: 2 for group in GROUPS})
        disposition = [r["legacy"]["status"] for r in rows]
        self.assertEqual(Counter(disposition), {COMPARABLE: 6, PARTIAL: 1, UNSUPPORTED: 5})
        self.assertEqual(historical["provider_requests"], 0)
        advisory = historical["adversarial"]
        self.assertEqual(len({r["id"] for r in advisory}), 9)
        self.assertTrue(all(r["provider_requests"] == 0 for r in advisory))

        # The actual historical brief IDs preserve the denominator. Every case
        # pin below belongs ONLY to this mock accounting protocol, not to a
        # media artifact, live model, reviewer report, or adjudication record.
        plan = [
            Case(
                "mock-qa94-v1-" + row["id"],
                GROUPS[case["group"]],
                row["legacy"]["status"],
                tuple(sha256(f"mock-accounting-only/v1/{row['id']}/{i}".encode()).hexdigest()
                      for i in range(PIN_COUNT)),
            )
            for case, row in zip(source, rows, strict=True)
        ]
        return plan

    def test_all_predeclared_briefs_survive_incomplete_mock_observations(self):
        plan = self.inventory()
        first = next(case for case in plan if case.defect == COMPARABLE)
        observations = [Observation(first, critic="pass")]
        observations.extend(Observation(case, critic="inconclusive") for case in plan if case.defect == PARTIAL)
        observations.extend(Observation(case, exclusion_reason=WHY) for case in plan if case.defect == UNSUPPORTED)
        # These statuses are only inputs to exercise accounting, not measured
        # model decisions. There are deliberately no human Vote objects.
        report = summarize(plan, reversed(observations))
        counts = report["totals"]
        self.assertEqual(counts, {
            "planned": 12, "missing": 5, "excluded": 5, "human_unresolved": 12,
            "critic_pass": 1, "critic_inconclusive": 1, "critic_unavailable": 10,
        })
        self.assertEqual([r["attempt"] for r in report["attempts"]], [c.attempt for c in plan])
        self.assertEqual(sum(r["exclusion_reason"] == WHY for r in report["attempts"]), 5)
        self.assertTrue(all(r["votes"] == () and r["adjudication"] is None for r in report["attempts"]))
        self.assertEqual({k: v["planned"] for k, v in report["groups"]["genre"].items()},
                         {group: 2 for group in GROUPS.values()})
        self.assertEqual(sum(x["planned"] for x in report["groups"]["defect"].values()), 12)
        for ineligible in ("human_decisive", "decisive_comparison", "false_pass", "false_failure"):
            self.assertEqual(counts.get(ineligible, 0), 0)  # no denominator; rates are N/A

    def test_reasoned_exclusion_cannot_also_report_a_result(self):
        case = self.inventory()[0]
        for reason in (" ", "x" * 601):
            with self.subTest(length=len(reason)), self.assertRaises(ValueError):
                Observation(case, exclusion_reason=reason)
        with self.assertRaises(ValueError):
            Observation(case, critic="pass", exclusion_reason=WHY)

    def test_duplicate_unknown_and_stale_records_cannot_replace_a_missing_slot(self):
        plan = self.inventory()
        valid = Observation(plan[0], exclusion_reason=WHY)
        unrelated = Observation(replace(plan[0], attempt=plan[0].attempt + ".foreign"), exclusion_reason=WHY)
        stale = Observation(replace(plan[0], pins=("0" * 64,) + plan[0].pins[1:]), exclusion_reason=WHY)
        for records in ([valid, valid], [unrelated], [stale]):
            with self.subTest(attempts=[r.case.attempt for r in records]), self.assertRaises(ValueError):
                summarize(plan, records)
        report = summarize(plan, [])
        self.assertEqual(report["totals"]["planned"], 12)
        self.assertEqual(report["totals"]["missing"], 12)
        self.assertEqual(report["totals"]["human_unresolved"], 12)

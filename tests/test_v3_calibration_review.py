"""Independent checks of calibration denominators and retained uncertainty."""
from dataclasses import FrozenInstanceError, replace
import unittest

from cutline.v3.calibration import Case, Observation, Vote, summarize, temporal_coverage


def labeled(case, critic, human):
    return Observation(case, critic, (Vote("alice", human, "Synthetic fixture rating"),
                                     Vote("bob", human, "Synthetic fixture rating")))


class CalibrationIndependentReview(unittest.TestCase):
    def test_complete_inventory_partitions_without_dropping_unavailable_attempts(self):
        pins = tuple(f"{i:064x}" for i in range(8))
        plan = tuple(Case(f"attempt-{i}", "science" if i < 3 else "fiction",
                          "flicker" if i % 2 else "frozen", pins) for i in range(6))
        records = (labeled(plan[0], "pass", "fail"), labeled(plan[1], "fail", "pass"),
                   labeled(plan[2], "inconclusive", "fail"),
                   Observation(plan[3], exclusion_reason="Decoder unavailable"),
                   labeled(plan[4], None, "pass"))
        report = summarize(plan, reversed(records))
        totals = report["totals"]
        self.assertEqual((totals["planned"], totals["false_pass"], totals["false_failure"]), (6, 1, 1))
        self.assertEqual((totals["human_pass"], totals["human_fail"], totals["human_unresolved"]), (2, 2, 2))
        for kind in ("genre", "defect"):
            self.assertEqual(sum(group["planned"] for group in report["groups"][kind].values()), 6)
            for field in ("false_pass", "false_failure", "critic_unavailable", "missing", "excluded"):
                self.assertEqual(sum(group.get(field, 0) for group in report["groups"][kind].values()), totals[field])
        self.assertEqual([row["attempt"] for row in report["attempts"]], [case.attempt for case in plan])
        self.assertEqual(report, summarize(plan, records))

    def test_inconclusive_adjudication_retains_disagreement_and_never_becomes_error_label(self):
        case = Case("attempt", "fiction", "motion", ("a" * 64,) * 8)
        observation = Observation(case, "pass", (Vote("alice", "pass", "Fixture"),
            Vote("bob", "fail", "Fixture")), Vote("carol", "inconclusive", "Evidence unavailable"))
        result = summarize([case], [observation])
        self.assertEqual(result["totals"], {"planned": 1, "human_inconclusive": 1, "critic_pass": 1, "disagreement": 1})
        self.assertEqual(result["attempts"][0]["adjudication"], observation.adjudication)

    def test_every_frozen_input_pin_participates_in_stale_result_rejection(self):
        case = Case("attempt", "fiction", "motion", ("a" * 64,) * 8)
        for index in range(8):
            pins = list(case.pins)
            pins[index] = "b" * 64
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "stale"):
                summarize([case], [Observation(replace(case, pins=tuple(pins)))])
        with self.assertRaises(FrozenInstanceError):
            case.genre = "changed"

    def test_exclusion_cannot_hide_evaluated_human_or_critic_result(self):
        case = Case("attempt", "fiction", "motion", ("a" * 64,) * 8)
        for changes in ({"critic": "inconclusive"}, {"votes": (Vote("alice", "fail", "Fixture"),)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                Observation(case, exclusion_reason="Excluded", **changes)

    def test_half_open_frame_coverage_does_not_count_neighboring_frames(self):
        result = temporal_coverage(90, (14, 15, 17, 18, 89), 15, 18)
        self.assertEqual(result, {"observed": 5, "total": 90, "defect_frames": 3, "defect_observed": 2})
        self.assertEqual(temporal_coverage(90, (), 15, 18)["defect_observed"], 0)
        for args in ((True, (), 0, 1), (90, (1.0,), 15, 18), (90, (), 18, 18), (90, (), 15, 91)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                temporal_coverage(*args)


if __name__ == "__main__":
    unittest.main()

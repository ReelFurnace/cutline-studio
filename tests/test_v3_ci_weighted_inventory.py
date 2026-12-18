"""Timing weights are a scheduling hint, not a test or fixture authority."""
from itertools import combinations, product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import v3_ci_inventory as ci


def _cases(*modules):
    return [type("Probe", (unittest.TestCase,), {
        "__module__": name, "runTest": lambda self: None,
    })() for name in modules]


def _flatten(groups):
    return [test_id for group in groups for test_id in group["test_ids"]]


class ShardWeightTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.profile = self.root / "tools" / "v3_ci_shard_weights_v1.json"
        self.profile.parent.mkdir()

    def load(self, value):
        self.profile.write_text(value, encoding="utf-8")
        return ci._load_module_weights(self.root)

    def test_hot_module_moves_boundary_without_changing_occurrences(self):
        a, b, c, d, e, f = ("test_" + name for name in "abcdef")
        cases = _cases(*([a] * 4 + [b] + [c] * 5 + [d] * 2 + [e] * 4 + [f] * 4))
        expected = [case.id() for case in cases]
        regular = ci.partition(cases, 4)
        hint = {b: 5000, d: 3000}
        weighted = ci.partition(cases, 4, module_ms=hint)
        self.assertEqual([len(s["test_ids"]) for s in regular], [5, 5, 6, 4])
        self.assertEqual([len(s["test_ids"]) for s in weighted], [4, 1, 5, 10])
        self.assertEqual(_flatten(weighted), expected)
        self.assertEqual(weighted, ci.partition(cases, 4, module_ms=hint))
        self.assertEqual(regular, ci.partition(cases, 4, module_ms={"test_not_discovered": 5000}))

    def test_minimax_matches_all_safe_cut_options_including_ties(self):
        for block_ms in product((100, 200, 400), repeat=5):
            for shards in range(1, len(block_ms) + 1):
                expected = min(
                    (max(sum(block_ms[a:b]) for a, b in zip((0, *cuts), (*cuts, len(block_ms)))), cuts)
                    for cuts in combinations(range(1, len(block_ms)), shards - 1)
                )
                with self.subTest(block_ms=block_ms, shards=shards):
                    self.assertEqual(ci._minimax_stops(block_ms, shards), [*expected[1], len(block_ms)])

    def test_weighting_cannot_split_interleaved_reentrant_modules(self):
        a, b, c, d, e, f, g, h = ("test_" + name for name in "abcdefgh")
        cases = _cases(a, b, a, c, d, c, e, f, g, e, h)
        groups = ci.partition(cases, 4, module_ms={b: 600_000, d: 1_000, h: 100_000})
        self.assertEqual(_flatten(groups), [case.id() for case in cases])
        self.assertEqual([group["modules"] for group in groups], [[a, b], [c, d], [e, f, g], [h]])
        self.assertEqual(len(groups[0]["test_ids"]), 3)
        with self.assertRaises(ci.QualificationError):
            ci.partition(cases, 5, module_ms={b: 600_000})

    def test_missing_and_invalid_profile_keep_equal_occurrence_fallback(self):
        cases = _cases("test_a", "test_b", "test_c", "test_d")
        original = ci.partition(cases, 4)
        self.assertEqual(ci._load_module_weights(self.root), {})
        for invalid in ("[]", '{"schema":2,"module_ms":{"test_a":1000}}',
                        '{"schema":true,"module_ms":{"test_a":1000}}',
                        '{"schema":1,"module_ms":{"test_a":true}}',
                        '{"schema":1,"module_ms":{"test_a":1,"test_a":1000}}',
                        '{"schema":1,"module_ms":{"../test_a":1000}}',
                        '{"schema":1,"module_ms":{"test_a":NaN}}',
                        '{"schema":1,"module_ms":{"test_a":999999999}}',
                        '{"schema":1,"module_ms":{}}' + " " * 16385):
            with self.subTest(invalid=invalid[:70]):
                weights = self.load(invalid)
                self.assertEqual(weights, {})
                self.assertEqual(ci.partition(cases, 4, module_ms=weights), original)
        self.assertEqual(self.load('{"schema":1,"module_ms":{"test_a":1000}}'), {"test_a": 1000})

    def test_plan_and_validation_use_same_hint_without_replacing_inventory(self):
        a, b, c, d, e, f = ("test_" + name for name in "abcdef")
        cases = _cases(*([a] * 4 + [b] + [c] * 5 + [d] * 2 + [e] * 4 + [f] * 4))
        self.load(json.dumps({"schema": 1, "module_ms": {b: 5000, d: 3000}}))
        with (patch.object(ci, "source_identity", return_value={"commit": "frozen"}),
              patch.object(ci, "discover", return_value=cases)):
            plan, ordered = ci.make_plan(self.root, "frozen", 4)
            self.assertEqual(ordered, cases)
            self.assertEqual(_flatten(plan["shards"]), plan["test_ids"])
            self.assertEqual([len(s["test_ids"]) for s in plan["shards"]], [4, 1, 5, 10])
            self.assertEqual(ci.validate_plan(self.root, "frozen", plan), cases)
            self.profile.unlink()
            with self.assertRaises(ci.QualificationError):
                ci.validate_plan(self.root, "frozen", plan)

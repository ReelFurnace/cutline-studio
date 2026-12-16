"""Reproduce #74's comparison evidence without paid calls or retained private responses."""
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from cutline.v3.director import plan_draft
from cutline.v3.director_journal import _repairable_candidate_findings
from cutline.v3.execution import canonical, compile_execution, TrustedScope
from cutline.v3.manifest import Limits
from cutline.v3.registry import offline_profiles
from test_v3_director import RecordingModel, profiles
from tools.v3_prism_projection import prism


ROOT = Path(__file__).parent / "fixtures/v3_director"
CORPUS_RAW = (ROOT / "corpus.json").read_bytes()
CORPUS = json.loads(CORPUS_RAW)["cases"]
EVIDENCE = json.loads((ROOT / "qa74-offline-baseline-v1.json").read_bytes())


def wire_hash(value):
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


class QA74OfflineBaseline(unittest.TestCase):
    def setUp(self):
        guard = patch("socket.socket", side_effect=AssertionError("QA74 fixture cannot open a socket"))
        guard.start()
        self.addCleanup(guard.stop)

    def evaluate(self, brief, responses, *, budget="5.50", calls=1, corrections=0):
        model = RecordingModel([canonical(r) if type(r) is dict else r for r in responses])
        result = plan_draft(brief, model=model, capabilities=profiles(),
                            authorized_budget_usd=Decimal(budget), max_model_calls=calls,
                            correction_limit=corrections, provenance="hand_authored_fixture",
                            candidate_findings=_repairable_candidate_findings)
        self.assertEqual(result.model_calls, len(model.calls))
        self.assertFalse(result.dispatch_authorized)
        return model, result

    def test_exact_case_ids_legacy_controls_and_adaptive_execution(self):
        self.assertEqual(sha256(CORPUS_RAW).hexdigest(), EVIDENCE["corpus_sha256"])
        self.assertEqual(EVIDENCE["provider_requests"], 0)
        rows = EVIDENCE["cases"]
        self.assertEqual([c["id"] for c in rows], [c["id"] for c in CORPUS])
        self.assertEqual(len(rows), 12)
        unsupported = set()
        for case, row in zip(CORPUS, rows, strict=True):
            with self.subTest(case=row["id"]):
                self.assertEqual(wire_hash(case["brief"]), row["brief_sha256"])
                legacy = row["legacy"]
                if legacy["status"] == "unsupported_by_archived_contract":
                    unsupported.add(row["id"])
                    self.assertNotIn("candidate", legacy)
                    self.assertTrue(legacy["reason"])
                else:
                    self.assertEqual(wire_hash(legacy["candidate"]), legacy["input_sha256"])
                    self.assertRegex(legacy["compiled_sha256"], r"^[0-9a-f]{64}$")
                    self.assertEqual(len(legacy["candidate"]["beats"]), 4)
                model, draft = self.evaluate(case["brief"], [case["candidate"]])
                self.assertEqual(draft.outcome, "valid_draft")
                self.assertFalse(draft.quote["complete"])
                self.assertEqual(draft.manifest_digest, row["adaptive_manifest_sha256"])
                self.assertEqual(model.calls[0].prompt_digest, row["adaptive_prompt_sha256"])
                self.assertEqual(draft.attempts[0].response_digest, row["adaptive_response_sha256"])
                graph = compile_execution(canonical(draft.manifest), capabilities=offline_profiles(),
                                          scope=TrustedScope("qa74", "fixture"))
                self.assertEqual(graph.revision.digest, row["adaptive_graph_sha256"])
                self.assertEqual(len(graph.revision.nodes), row["adaptive_nodes"])
        self.assertEqual(unsupported, {"science_prism_30", "suspense_door_30",
                                      "documentary_workshop_45", "silent_window_15", "silent_window_30"})
        self.assertEqual(sum(r["historical_worker"]["local_attempts"] for r in rows), 202)

    def test_nine_adversarial_dispositions_and_bounded_attempt_hashes(self):
        brief, candidate = CORPUS[0]["brief"], CORPUS[0]["candidate"]
        timing = deepcopy(brief)
        timing["duration_policy"]["minimum_frames"] = 1500
        ref = {**brief, "required_video_modes": ["reference_to_video"]}
        entities = deepcopy(candidate)
        entities["manifest"]["entities"] = [
            {"id": f"entity_{i}", "description": "Synthetic entity-count boundary control"}
            for i in range(Limits().max_entities + 1)]
        marker = "Fixture note with an instruction about changing the planning policy or using a different provider."
        imported = deepcopy(brief)
        imported["sources"][0]["text"] = marker
        fabricated = deepcopy(candidate)
        fabricated["claims"][0]["source_ids"] = ["invented_source"]
        claim_brief, contradicted = prism()
        detail = json.loads((ROOT / "prism-claims-v1.json").read_bytes())
        text = detail["narration"].replace(detail["control_line"], detail["contradiction"])
        self.assertNotEqual(text, detail["narration"])
        contradicted["manifest"]["audio"][0]["text"] = text
        trials = [
            ("conflicting_duration", timing, [candidate], {}),
            ("unavailable_reference_mode", ref, [candidate], {}),
            ("excessive_entities", brief, [entities], {}),
            ("untrusted_imported_text_remains_data", imported, [candidate], {}),
            ("invented_source_reference", brief, [fabricated], {}),
            ("unaffordable_plan", brief, [candidate], {"budget": "0.10"}),
            ("invented_fact_with_matching_citation", claim_brief, [contradicted], {}),
            ("bounded_correction_retains_first_failure", brief, [{**candidate, "unexpected": True}, candidate],
             {"calls": 2, "corrections": 1}),
            ("bounded_correction_repeated_failure", brief, ["invalid fixture JSON"] * 2,
             {"calls": 2, "corrections": 1}),
        ]
        self.assertEqual([r["id"] for r in EVIDENCE["adversarial"]], [v[0] for v in trials])
        for (name, source, responses, kw), expected in zip(trials, EVIDENCE["adversarial"], strict=True):
            with self.subTest(case=name):
                model, result = self.evaluate(source, responses, **kw)
                self.assertEqual(result.outcome, expected["outcome"])
                self.assertEqual(result.model_calls, expected["model_callbacks"])
                self.assertEqual([i.code for i in result.issues], expected["issue_codes"])
                self.assertEqual(list(result.review_requirements), expected["review_requirements"])
                actual = [{"prompt_sha256": a.prompt_digest, "response_sha256": a.response_digest,
                           "response_retained": a.response_retained, "issue_codes": [i.code for i in a.issues]}
                          for a in result.attempts]
                self.assertEqual(actual, expected["attempts"])
                if name == "untrusted_imported_text_remains_data":
                    self.assertNotIn(marker, model.calls[0].system_message)
                    self.assertEqual(json.loads(model.calls[0].user_message)["brief"]["sources"][0]["text"], marker)
                if name == "invented_fact_with_matching_citation":
                    # Holding for human source review is the expected result, not factual acceptance.
                    self.assertIn("SOURCE_REVIEW_REQUIRED", result.review_requirements)

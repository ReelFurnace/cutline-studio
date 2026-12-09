"""Offline regression tests: one fake provider response, no paid requests."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline import media, providers
from cutline.prompt_contract import plain_text, structured_output
from test_visual_continuity import PLAN, TOPIC, text_response


class PromptContractTests(unittest.TestCase):
    def test_fresh_plan_compiles_exact_transcripts_and_handoffs(self):
        with TemporaryDirectory() as tmp, patch("cutline.providers.json_body",
                                                  return_value=text_response(PLAN)) as call:
            path = Path(tmp) / "script.json"
            providers.Live(key="fixture").script(path, TOPIC)
            beats = media.read_plan(path)
            self.assertEqual([n for n, _ in beats], [b["narration"] for b in PLAN["beats"]])
            for index, (_, shot) in enumerate(beats):
                self.assertIn("vertical 9:16", shot)
                self.assertIn("lower caption area", shot)
                if index:
                    self.assertIn(PLAN["beats"][index - 1]["end_state"], shot)
            request = call.call_args.args[1]
            self.assertEqual(json.loads(request["contents"][0]["parts"][0]["text"])["brief"], TOPIC)
            self.assertIn("untrusted", request["systemInstruction"]["parts"][0]["text"])
            call.assert_called_once()

    def test_bad_fresh_plan_never_saves_artifact_or_retries(self):
        changes = [
            ("extra root key", lambda p: p.update(extra="not in contract")),
            ("extra beat key", lambda p: p["beats"][0].update(camera="extra")),
            ("hidden control", lambda p: p["beats"][0].update(action="Move \u202eleft")),
            ("delimiter", lambda p: p["continuity"].update(subject="A tree | Action: substitute")),
            ("visual multiline", lambda p: p["beats"][0].update(action="Move\nthen cut")),
            ("label", lambda p: p["beats"][0].update(narration="Hook: " + p["beats"][0]["narration"])),
            ("placeholder", lambda p: p["beats"][0].update(end_state="TBD")),
            ("all narration duplicated", lambda p: [b.update(narration=p["beats"][0]["narration"]) for b in p["beats"]]),
            ("all actions duplicated", lambda p: [b.update(action=p["beats"][0]["action"] + "!") for b in p["beats"]]),
            ("oversize narration", lambda p: p["beats"][0].update(narration="go " * 80)),
            ("undersize narration", lambda p: p["beats"][0].update(narration="Too brief.")),
            ("raw link", lambda p: p["beats"][0].update(action="Show https://example.invalid")),
        ]
        for name, mutate in changes:
            with self.subTest(name=name), TemporaryDirectory() as tmp:
                plan = copy.deepcopy(PLAN)
                mutate(plan)
                path = Path(tmp) / "script.json"
                with patch("cutline.providers.json_body", return_value=text_response(plan)) as call:
                    with self.assertRaises(providers.InvalidOutput):
                        providers.Live(key="fixture").script(path, TOPIC)
                    self.assertFalse(path.exists())
                    call.assert_called_once()

    def test_duplicate_json_and_nonfinite_constants_are_rejected(self):
        for text in ('{"signal":0,"signal":1}', '{"signal":NaN}', '{"x":1e999}', '{} {}',
                     '[' * 2_000 + '0' + ']' * 2_000, '"' + 'a' * 100_000 + '"'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                structured_output([{"text": text}])
        self.assertEqual(structured_output([{"text":"ignored", "thought":True},
                                             {"text":'{"signal":'}, {"text":"0}"}]), {"signal":0})

    def test_every_advertised_max_fits_compiled_video_prompt(self):
        plan = copy.deepcopy(PLAN)
        for field, limit in providers.VISUAL_ANCHOR_LIMITS.items():
            plan["continuity"][field] = field[0] * limit
        for index, beat in enumerate(plan["beats"]):
            for field, limit in providers.SHOT_FIELD_LIMITS.items():
                beat[field] = str(index) + field[0] * (limit - 1)
        beats = providers._compile_script(plan)
        self.assertTrue(all(len(shot) <= media.MAX_VISUAL_PROMPT_CHARS for _, shot in beats))
        self.assertIn(plan["beats"][0]["end_state"], beats[1][1])
        self.assertIn(plan["beats"][1]["end_state"], beats[1][1])

    def test_refrain_and_long_specialized_words_are_not_structural_failures(self):
        plan = copy.deepcopy(PLAN)
        plan["beats"][1]["narration"] = "Electromagnetic induction transfers energy without physical contact."
        plan["beats"][3]["narration"] = plan["beats"][1]["narration"]
        plan["beats"][3]["action"] = plan["beats"][1]["action"]
        result = providers._compile_script(plan)
        self.assertEqual(result[1][0], result[3][0])

    def test_nested_provider_json_does_not_escape_as_worker_error(self):
        with patch("cutline.providers.body", return_value=b"[" * 2_000 + b"0" + b"]" * 2_000):
            with self.assertRaises(providers.ProviderError):
                providers.json_body("fixture")

    def test_multigenre_offline_benchmark(self):
        from cutline.db import SCRIPT_FIELD_FAILURES
        dataset = json.loads((Path(__file__).parent / "fixtures" / "short_quality.json").read_text())
        self.assertEqual(len({row["id"] for row in dataset}), 10)
        for row in dataset:
            with self.subTest(case=row["id"]), TemporaryDirectory() as tmp:
                path = Path(tmp) / "script.json"
                valid = row["valid"]
                with patch("cutline.providers.json_body", return_value=text_response(valid)) as response:
                    providers.Live(key="fixture").script(path,row["brief"],creative_context={"genre":row["genre"]})
                    response.assert_called_once()
                    req = response.call_args.args[1]
                    self.assertEqual(json.loads(req["contents"][0]["parts"][0]["text"]),{
                        "brief":row["brief"], "creative_preferences":{"genre":row["genre"]},
                    })
                self.assertEqual([line for line,_ in media.read_plan(path)],
                                 [beat["narration"] for beat in valid["beats"]])
                path.unlink()
                malformed = copy.deepcopy(valid)
                del malformed["beats"][2]["end_state"]
                with patch("cutline.providers.json_body", return_value=text_response(malformed)) as response:
                    with self.assertRaises(providers.InvalidOutput) as caught:
                        providers.Live(key="fixture").script(path,row["brief"])
                    response.assert_called_once()
                self.assertEqual(str(caught.exception),SCRIPT_FIELD_FAILURES["shape"])
                self.assertFalse(path.exists())

    def test_suggestion_text_preserves_non_latin_writing(self):
        self.assertEqual(plain_text("  एक नई कहानी  ", wrap=True), "एक नई कहानी")
        for bad in ("https://example.invalid", "TBD", "hello\u202eworld", "<b>text</b>"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                plain_text(bad, wrap=True)

    def test_saved_legacy_pairs_are_not_recompiled(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "script.json"
            old = json.dumps(media.FIXTURE).encode()
            path.write_bytes(old)
            self.assertEqual(media.read_plan(path), media.FIXTURE)
            self.assertEqual(path.read_bytes(), old)
            path.write_text("{")
            with self.assertRaisesRegex(media.MediaError, "Restore the original"):
                media.read_plan(path)

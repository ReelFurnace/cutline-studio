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
            ("duplicate narration", lambda p: p["beats"][1].update(narration=p["beats"][0]["narration"])),
            ("duplicate action", lambda p: p["beats"][1].update(action=p["beats"][0]["action"] + "!")),
            ("too many words", lambda p: p["beats"][0].update(narration="go " * 29)),
            ("too few words", lambda p: p["beats"][0].update(narration="Unnecessarily complicated terminology dominates this explanation.")),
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
        for text in ('{"signal":0,"signal":1}', '{"signal":NaN}', '{} {}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                structured_output([{"text": text}])
        self.assertEqual(structured_output([{"text":"ignored", "thought":True},
                                             {"text":'{"signal":'}, {"text":"0}"}]), {"signal":0})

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

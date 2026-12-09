import base64
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline import media, providers
from cutline.db import Store
from cutline.engine import Engine


TOPIC = "What if your height doubled every second?"
PLAN = {
    "continuity": {
        "subject": "The same adult with short black hair, orange rain jacket, navy jeans and white sneakers",
        "world": "One rain-soaked city block beside a brick apartment and a blue bus stop at dawn",
        "style": "Realistic science documentary, cool steel blue, warm skin, restrained camera movement",
    },
    "beats": [
        {
            "narration": "Imagine waking up and finding that your height doubles every second, starting with a first stretch past the doorway.",
            "action": "Follow the adult as they stand outside the doorway and their head rises above the brick lintel.",
            "end_state": "The adult's orange shoulders reach the lintel, with the blue bus stop visible.",
        },
        {
            "narration": "A second later, the apartment windows are at eye level, and a regular city block becomes your measuring tape.",
            "action": "Tilt up as the adult grows past the apartment windows; keep the blue bus stop in view for scale.",
            "end_state": "The adult's eye line meets the third-floor windows across from the blue bus stop.",
        },
        {
            "narration": "Growing twice as tall makes a body roughly eight times as heavy, but legs don't get eight times stronger.",
            "action": "Cut to a close-up of the same white sneakers as the pavement bows under their weight by the blue bus stop.",
            "end_state": "Both white sneakers press a shallow bowl into the pavement by the blue bus stop.",
        },
        {
            "narration": "Before you could watch the whole city shrink beneath you, your own weight would make it impossible to stand.",
            "action": "Pull back as the adult braces on the brick apartment, their knees buckle and they sit in the street.",
            "end_state": "The same adult is seated alongside the brick apartment and still towers over the bus stop.",
        },
    ],
}


def text_response(plan):
    return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(plan)}]}}]}


def narration_response():
    pcm = b"\x01\x00" * (7 * 24000)
    return {"status": "completed", "steps": [{"type": "model_output", "content": [{
        "type": "audio", "mime_type": "audio/pcm", "sample_rate": 24000,
        "data": base64.b64encode(pcm).decode("ascii"),
    }]}]}


def clip_response(receipt):
    return {"id": receipt, "status": "completed", "steps": [{"type": "model_output", "content": [{
        "type": "video", "mime_type": "video/mp4", "data": base64.b64encode(b"offline fake clip bytes").decode("ascii"),
    }]}]}


class VisualContinuity(unittest.TestCase):
    def test_height_run_pins_visual_handoffs_and_resumes_same_request(self):
        with TemporaryDirectory() as tmp:
            store = Store(tmp)
            rid = store.create(TOPIC, "Aoede", "live", 500)
            directory = store.root / rid
            directory.mkdir()
            (directory / "preflight.mp4").touch()
            clip_posts, voice_posts, planning_posts, polls = [], [], [], []

            def http(url, payload=None, *_args, **_kwargs):
                if url.endswith(":generateContent"):
                    planning_posts.append(payload)
                    return text_response(PLAN)
                if url == providers.GOOGLE_INTERACTIONS and isinstance(payload["input"], list):
                    voice_posts.append(payload)
                    return narration_response()
                if url == providers.GOOGLE_INTERACTIONS:
                    clip_posts.append(payload)
                    return {"id": f"fixture_receipt_{len(clip_posts)}"}
                receipt = url.rsplit("/", 1)[-1]
                polls.append(receipt)
                if polls == ["fixture_receipt_1"]:
                    raise providers.ProviderError("Offline interruption after the first receipt.")
                return clip_response(receipt)

            def fake_render(path, *_args):
                path.write_bytes(b"fake export")

            # Real production orchestration and provider payloads; HTTP and local movie
            # decoding/encoding are fakes. WAV normalization and budgeting stay real.
            with patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE":"1"}), \
                    patch("cutline.engine.shutil.which", return_value="/fixture"), \
                    patch("cutline.providers.json_body", side_effect=http), \
                    patch("cutline.engine.media.checked_clip"), \
                    patch("cutline.engine.media.render", side_effect=fake_render), \
                    patch("cutline.engine.media.verify"):
                worker=Engine(store, live=providers.Live(key="fixture"),poll_delay=0)
                for _ in range(16):
                    self.assertTrue(worker.tick())
                    if store.view(rid)["state"]=="hold":
                        break
                self.assertEqual(store.view(rid)["state"],"hold")
                self.assertEqual(len(clip_posts), 1)
                with store.tx(False) as cx:
                    pinned = cx.execute("SELECT manifest FROM runs WHERE id=?", (rid,)).fetchone()[0]
                self.assertIsNotNone(pinned)
                store.resume(rid)
                worker=Engine(store, live=providers.Live(key="fixture"),poll_delay=0)
                for _ in range(32):
                    self.assertTrue(worker.tick())
                    if store.view(rid)["state"] in ("review","hold"):
                        break

            result = store.view(rid)
            self.assertEqual(result["state"], "review", result["public_error"])
            self.assertEqual(len(planning_posts), 1)
            self.assertEqual(len(voice_posts), 4)
            self.assertEqual(len(clip_posts), 4)
            self.assertEqual(polls.count("fixture_receipt_1"), 2)
            with store.tx(False) as cx:
                self.assertEqual(pinned, cx.execute("SELECT manifest FROM runs WHERE id=?", (rid,)).fetchone()[0])
            manifest = json.loads(pinned)
            transcript = [beat["narration"] for beat in PLAN["beats"]]
            self.assertEqual([shot["text"] for shot in manifest], transcript)
            self.assertEqual([req["input"][0]["content"][0]["text"] for req in voice_posts], transcript)
            request = planning_posts[0]
            self.assertEqual(json.loads(request["contents"][0]["parts"][0]["text"]),
                             {"brief": TOPIC, "creative_preferences": {}})
            self.assertIn("not a different character", request["systemInstruction"]["parts"][0]["text"])
            self.assertIn("species", request["systemInstruction"]["parts"][0]["text"])
            self.assertIn("A close-up need not show the whole subject", request["systemInstruction"]["parts"][0]["text"])
            for index, (shot, submitted) in enumerate(zip(manifest, clip_posts)):
                prompt = shot["prompt"]
                for value in PLAN["continuity"].values():
                    self.assertIn(value, prompt)
                if index:
                    self.assertIn("preceding shot (framing may change): "+PLAN["beats"][index-1]["end_state"], prompt)
                self.assertIn("Action: "+PLAN["beats"][index]["action"], prompt)
                self.assertIn("End state: "+PLAN["beats"][index]["end_state"], prompt)
                self.assertEqual(submitted["input"], prompt+" No dialogue, narration, music or on-screen text.")
                self.assertEqual(submitted["response_format"]["duration"], "7s")

    def test_bad_plan_is_rejected_before_any_narration_or_video(self):
        plan = copy.deepcopy(PLAN)
        del plan["beats"][0]["end_state"]
        with TemporaryDirectory() as tmp:
            store = Store(tmp)
            rid = store.create(TOPIC, "Aoede", "live", 500)
            directory = store.root / rid
            directory.mkdir()
            (directory / "preflight.mp4").touch()
            with patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE":"1"}), \
                    patch("cutline.engine.shutil.which", return_value="/fixture"), \
                    patch("cutline.providers.json_body", return_value=text_response(plan)) as http:
                self.assertTrue(Engine(store, live=providers.Live(key="fixture")).tick())
            self.assertFalse((directory / "script.json").exists())
            http.assert_called_once()
            self.assertEqual([(step["name"], step["state"]) for step in store.view(rid)["steps"]],
                             [("script","rejected")])

    def test_invalid_anchor_shape_is_not_silently_truncated(self):
        cases = [
            ("continuity", None),
            ("continuity", {"subject": "A"*161, "world": "A block", "style": "Documentary"}),
            ("continuity", {"subject": "A human\nA dragon", "world": "A block", "style": "Realistic"}),
            ("continuity", {"subject": "A human", "world": "A block", "style": " "}),
        ]
        for field, invalid in cases:
            with self.subTest(value=invalid), TemporaryDirectory() as tmp:
                path = Path(tmp) / "script.json"
                with patch("cutline.providers.json_body", return_value=text_response({**PLAN, field: invalid})) as http:
                    with self.assertRaisesRegex(providers.InvalidOutput, "missing or unexpected fields|unusable storyboard (subject|style) anchor"):
                        providers.Live(key="fixture").script(path, TOPIC)
                    self.assertFalse(path.exists())
                    http.assert_called_once()

    def test_a_dragon_remains_valid_when_it_is_the_planned_subject(self):
        plan = copy.deepcopy(PLAN)
        plan["continuity"]["subject"] = "The same young paper dragon with folded teal wings and a creased snout"
        plan["continuity"]["world"] = "An animator's desk with white graph paper and warm lamp light"
        dragon_action = "The dragon unfolds its paper wings as the camera tilts up."
        plan["beats"][0].update(action=dragon_action, end_state="The dragon's teal wings are fully open.")
        with TemporaryDirectory() as tmp:
            script = Path(tmp) / "script.json"
            with patch("cutline.providers.json_body", return_value=text_response(plan)):
                providers.Live(key="fixture").script(script, "How animators make paper dragons move")
            self.assertTrue(all(plan["continuity"]["subject"] in prompt for _,prompt in media.read_plan(script)))
            self.assertIn(dragon_action, media.read_plan(script)[0][1])

    def test_legacy_pairs_are_read_unchanged_without_replanning(self):
        with TemporaryDirectory() as tmp:
            store = Store(tmp)
            rid = store.create(TOPIC, "Aoede", "live", 500)
            directory = store.root / rid
            directory.mkdir()
            original = json.dumps(media.FIXTURE).encode("utf-8")
            script = directory / "script.json"
            script.write_bytes(original)
            (directory / "preflight.mp4").touch()
            with patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE":"1"}), \
                    patch("cutline.engine.shutil.which", return_value="/fixture"), \
                    patch("cutline.providers.json_body", side_effect=providers.DefiniteRejection("Stopped after plan.")) as http:
                self.assertTrue(Engine(store, live=providers.Live(key="fixture")).tick())
            self.assertEqual(script.read_bytes(), original)
            self.assertEqual(media.read_plan(script), media.FIXTURE)
            http.assert_called_once()
            url, payload, _ = http.call_args.args
            self.assertEqual(url, providers.GOOGLE_INTERACTIONS)
            self.assertEqual(payload["input"][0]["content"][0]["text"], media.FIXTURE[0][0])

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cutline.providers import BEAT_DIRECTION, GOOGLE_INTERACTIONS, NARRATOR_STYLE, Live


class VoiceDirectionTests(unittest.TestCase):
    def test_beat_direction_preserves_exact_transcript_voice_and_single_request(self):
        text = "A curious thing happens next. The light curves in a way you might not expect."
        pcm = base64.b64encode(b"\0\0"*48000).decode()
        fake_response = {
            "status": "completed",
            "steps": [{"type": "model_output", "content": [{
                "type": "audio", "mime_type": "audio/l16", "data": pcm,
            }]}],
        }
        with tempfile.TemporaryDirectory() as directory:
            for beat in range(1, 5):
                with self.subTest(beat=beat), patch(
                    "cutline.providers.json_body", return_value=fake_response,
                ) as call:
                    path = Path(directory)/f"speech-{beat}.wav"
                    Live().narrate(path, text, "Aoede", beat=beat)
                    call.assert_called_once()
                    url, payload, _ = call.call_args.args
                    self.assertEqual(url, GOOGLE_INTERACTIONS)
                    self.assertEqual(payload["model"], "gemini-3.8-flash-tts")
                    self.assertEqual(payload["generation_config"]["speech_config"], [{"voice":"Aoede"}])
                    annotation, = payload["input"][0]["content"]
                    self.assertEqual(annotation["text"], text)
                    self.assertEqual(annotation["annotations"], [{
                        "type": "speech_metadata", "style": NARRATOR_STYLE+BEAT_DIRECTION[beat-1],
                    }])
                    self.assertTrue(path.is_file())

    def test_unknown_beat_does_not_index_or_inject_direction(self):
        with patch("cutline.providers.json_body") as call:
            call.side_effect = RuntimeError("Stop after inspecting the request")
            for beat in (None, True, 0, 5, "2"):
                with self.subTest(beat=beat), self.assertRaises(RuntimeError):
                    Live().narrate(Path("unused.wav"), "Transcript.", "Charon", beat=beat)
                _, payload, _ = call.call_args.args
                annotation, = payload["input"][0]["content"]
                self.assertEqual(annotation["annotations"][0]["style"], NARRATOR_STYLE.strip())


if __name__ == "__main__":
    unittest.main()

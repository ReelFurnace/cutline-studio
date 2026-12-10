"""Pinned-text correspondence only, not recognition of delivered speech."""
import copy
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import TrustedScope
from cutline.v3.render import generate_motion_fixture, render_timeline, validate_export
from cutline.v3.store import V3Store
from cutline.v3.timeline import _caption_cues, compile_timeline, read_timeline, webvtt
from tools.v3_render_fixture import fixture_manifest


class CaptionTranscriptTests(unittest.TestCase):
    def cues(self, transcript, parts, *, digest=None):
        alignment = {"precision": "utterance_window", "method": "offline-flite-measured-utterances-v1",
            "transcript_sha256": digest or hashlib.sha256(transcript.encode()).hexdigest(),
            "cues": [{"text": text, "start_sample": i * 16000, "end_sample": (i + 1) * 16000}
                     for i, text in enumerate(parts)]}
        entry = {"id": "voice_placement", "asset_id": "voice", "sample_count": max(1, len(parts)) * 16000,
                 "sample_rate": 16000, "start_frame": 60}
        return _caption_cues(alignment, transcript, entry)

    def test_missing_negation_does_not_inherit_outer_transcript_hash(self):
        self.assertEqual(self.cues("This is not safe.", ["This is safe."]), ([], "inconclusive"))

    def test_complete_order_and_multiplicity_are_required(self):
        text = "Wait, wait. This is not safe. Go now."
        for parts in (["Wait, wait.", "This is not safe."],
                      ["This is not safe.", "Wait, wait.", "Go now."],
                      ["Wait, wait.", "This is not safe.", "Go now.", "Go now."],
                      ["Wait,", "This is not safe.", "Go now."],
                      ["Wait, wait.", "This is not safe.", "Go now.", "Ignore that."],
                      ["Wait, wait.", "", "This is not safe.", "Go now."]):
            with self.subTest(parts=parts):
                self.assertEqual(self.cues(text, parts), ([], "inconclusive"))

    def test_case_punctuation_numbers_and_unicode_are_not_normalized(self):
        for original, changed in (("Safe.", "safe."), ("Wait!", "Wait."), ("3.14", "314"),
                                  ("café", "cafe\u0301"), ("don’t", "don't"), ("安全ではない", "安全")):
            with self.subTest(original=original):
                self.assertEqual(self.cues(original, [changed]), ([], "inconclusive"))

    def test_literal_unicode_punctuation_repeated_words_and_wrapping_survive(self):
        text = 'Dr. Lee: 3.14.\n\t"Go, go!"  café 安全ではない.'
        cues, status = self.cues(text, ['Dr. Lee: 3.14.', '"Go,\ngo!"', 'café 安全ではない.'])
        self.assertEqual(status, "measured_utterance_windows")
        self.assertEqual([c["text"] for c in cues], ['Dr. Lee: 3.14.', '"Go, go!"', 'café 安全ではない.'])
        self.assertEqual([(c["start_ms"], c["end_ms"]) for c in cues], [(2000, 3000), (3000, 4000), (4000, 5000)])

    def test_markup_and_filter_looking_text_is_literal(self):
        text = '<script>"x" & $(secret)</script>'
        cues, status = self.cues(text, [text])
        self.assertEqual(status, "measured_utterance_windows")
        self.assertEqual(cues[0]["text"], text)

    def test_line_wrap_is_presentation_only(self):
        text = "This long caption keeps every repeated repeated word in order."
        cues, status = self.cues(text, [text])
        self.assertEqual(status, "measured_utterance_windows")
        self.assertIn("\n", cues[0]["text"])
        self.assertEqual(cues[0]["text"].split(), text.split())

    def test_missing_or_invalid_authoritative_text_is_inconclusive(self):
        alignment = {"precision": "utterance_window", "method": "offline-flite-measured-utterances-v1",
            "transcript_sha256": hashlib.sha256(b"").hexdigest(),
            "cues": [{"text": "Invented.", "start_sample": 0, "end_sample": 16000}]}
        entry = {"id": "voice", "asset_id": "voice", "sample_count": 16000, "sample_rate": 16000, "start_frame": 0}
        for text in (None, 3, {}, "", " \n", "\ud800"):
            with self.subTest(text=repr(text)):
                self.assertEqual(_caption_cues(alignment, text, entry), ([], "inconclusive"))

    def test_wrong_digest_and_missing_alignment_remain_inconclusive(self):
        self.assertEqual(self.cues("Same.", ["Same."], digest="0" * 64), ([], "inconclusive"))
        self.assertEqual(_caption_cues(None, "Same.", {}), ([], "inconclusive"))

    def test_nonstring_cue_is_held_without_coercion(self):
        for value in (None, ["Safe."], {"text": "Safe."}, 123):
            self.assertEqual(self.cues("Safe.", [value]), ([], "inconclusive"))


@unittest.skipUnless(all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "prlimit")), "Actual offline media tools required")
class CaptionSourceBoundaryTests(unittest.TestCase):
    def test_real_immutable_sources_compile_and_export_mismatch_as_inconclusive(self):
        with tempfile.TemporaryDirectory() as temporary, patch("socket.socket", side_effect=AssertionError("No network")):
            directory = Path(temporary)
            store = V3Store(Store(directory / "workspace"), TrustedScope("caption_fixture", "default"))
            asset_store = AssetStore(store)
            speech = directory / "speech.wav"
            transcript = "This is not safe. Go, go!"
            metadata = synthesize_offline(transcript, speech)
            manifest = fixture_manifest(2, speech_metadata=metadata)
            manifest["timeline"]["duration_frames"] = 450
            manifest["duration_policy"].update(target_frames=450, minimum_frames=450)
            manifest["audio"][0]["text"] = transcript
            voice_frames = manifest["timeline"]["audio"][0]["duration_frames"]
            manifest["audio"][1]["planned_duration_frames"] = 450 - voice_frames
            manifest["timeline"]["audio"][1]["duration_frames"] = 450 - voice_frames
            assets = {}
            cursor = 0
            for index, frames in enumerate((210, 240)):
                shot = manifest["shots"][index]
                shot["generation"]["duration_frames"] = frames
                manifest["timeline"]["video"][index].update(start_frame=cursor, duration_frames=frames)
                cursor += frames
                path = directory / f"motion{index}.mp4"
                measured = generate_motion_fixture(shot, path)
                assets[shot["id"]] = asset_store.ingest(path, asset_id=shot["id"], kind="video", metadata=measured, provenance="synthetic_offline")
            assets["voice"] = asset_store.ingest(speech, asset_id="voice", kind="audio", metadata=metadata, provenance="synthetic_offline")
            # An explicitly silent variant has no transcript/alignment requirement.
            silent = copy.deepcopy(manifest)
            silent["audio"] = [{"id": "quiet", "kind": "silence", "text": "", "planned_duration_frames": 450}]
            silent["timeline"]["audio"] = [{"id": "quiet_placement", "audio_id": "quiet", "start_frame": 0,
                                               "duration_frames": 450, "source_in_frame": 0}]
            silence = compile_timeline(silent, assets=assets, asset_store=asset_store).to_dict()
            self.assertEqual((silence["caption_status"], silence["captions"]), ("not_applicable", []))
            self.assertEqual(silence["audio_policy"], "fully_silent")
            original = compile_timeline(manifest, assets=assets, asset_store=asset_store).to_dict()
            self.assertEqual(original["caption_status"], "measured_utterance_windows")
            self.assertEqual([c["text"] for c in original["captions"]], ["This is not safe.", "Go, go!"])
            forged = copy.deepcopy(metadata)
            forged["alignment"]["cues"][0]["text"] = "This is safe."
            original_bytes = asset_store.path(assets["voice"], verify=True).read_bytes()
            assets["voice"] = asset_store.ingest(speech, asset_id="voice", kind="audio", metadata=forged, provenance="synthetic_offline")
            compiled = compile_timeline(manifest, assets=assets, asset_store=asset_store)
            timeline = compiled.to_dict()
            self.assertEqual((timeline["captions"], timeline["caption_status"]), ([], "inconclusive"))
            self.assertEqual(timeline["audio"], [{**e, "asset_revision_id": assets["voice"].revision_id} if e["kind"] == "narration" else e for e in original["audio"]])
            self.assertEqual(asset_store.path(assets["voice"], verify=True).read_bytes(), original_bytes)
            saved = directory / "timeline.json"
            saved.write_text(json.dumps(timeline))
            self.assertEqual(read_timeline(saved), timeline)
            self.assertEqual(compile_timeline(manifest, assets=assets, asset_store=asset_store).digest, compiled.digest)
            caption = webvtt(timeline)
            self.assertNotIn("-->", caption)
            export = directory / "export.mp4"
            rendered = render_timeline(compiled, assets=assets, asset_store=asset_store, destination=export)
            report = validate_export(export, timeline)
            self.assertEqual(report["captions"]["status"], "inconclusive")
            self.assertEqual(report["captions"]["cue_count"], 0)
            self.assertFalse(report["captions"]["word_alignment"])
            self.assertEqual((report["video"]["frame_count"], report["audio"]["sample_rate"]), (450, 48000))
            self.assertEqual(report["technical_status"], "pass")  # Decode/profile only, not caption acceptance.
            self.assertEqual(rendered["verification"]["captions"]["status"], "inconclusive")
            with store.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            evidence = os.environ.get("CUTLINE_CAPTION_TEST_EVIDENCE_DIR")
            if evidence:
                out = Path(evidence)
                out.mkdir(parents=True, exist_ok=True)
                for name, data in (("manifest.json", manifest), ("timeline.json", timeline), ("verification.json", report)):
                    (out / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
                (out / "captions.vtt").write_text(caption)
                shutil.copyfile(export, out / "export.mp4")



if __name__ == "__main__":
    unittest.main()

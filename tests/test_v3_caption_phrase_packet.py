"""Static rules for the hosted phrase packet; real rendering is a Verify job."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cutline.v3.execution import digest_json
from cutline.v3.media_probe import sha256_file

from tools.v3_caption_phrase_packet import (
    MISSING_REPEAT, PHRASES, REQUIRED_FILES, SCHEMA, _held_edit, _scene, _verify_phrase_windows,
    compare_observations, record_review,
)
from tools.v3_candidate_evidence import EvidenceError


class CaptionPhrasePacketTests(unittest.TestCase):
    def test_listening_comparison_preserves_repeated_and_ordered_words(self):
        self.assertEqual(compare_observations({}), {key: "not_assessed" for key in
                         ("crossing", "repeat", "number", "missing_repeat_control")})
        statuses = compare_observations({"crossing": "   ", "repeat": "GO, GO. The bell is ringing!",
            "number": "Now count 1,024.", "missing_repeat_control": MISSING_REPEAT})
        self.assertEqual(statuses, {"crossing": "not_assessed", "repeat": "match", "number": "match",
                                    "missing_repeat_control": "mismatch"})
        for phrase in ("Go go go the bell is ringing.", MISSING_REPEAT, "The bell is ringing, go go."):
            with self.subTest(phrase=phrase):
                self.assertEqual(compare_observations({"repeat": phrase})["repeat"], "mismatch")
        for phrase in ("Now count 1,025.", "Now count 1,024.5.", "Now count 1,024,000.", "Now count 10 24.",
                       "Now count one thousand and twenty-four."):
            with self.subTest(phrase=phrase):
                self.assertEqual(compare_observations({"number": phrase})["number"], "mismatch")
        for invalid in ({"not_fixture": "text"}, {"repeat": True}, {"number": "1024\u200b"},
                        {"repeat": "x" * 251}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(EvidenceError, "OBSERVATION_INVALID"):
                compare_observations(invalid)

    def test_manual_comparison_records_bound_scores_and_refuses_changed_packet_bytes(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            packet = directory / "packet"
            packet.mkdir()
            files = {}
            for name in REQUIRED_FILES:
                file = packet / name
                file.write_text(name)
                files[name] = {"sha256": sha256_file(file), "size_bytes": file.stat().st_size}
            source = {"commit": "a" * 40, "tree": "b" * 40, "components_sha256": "c" * 64}
            (packet / "packet.json").write_text(json.dumps({"schema_version": SCHEMA, "source": source,
                "files": files, "files_digest": digest_json(files), "auditory_transcript_status": "not_assessed"}))
            observations = directory / "observations.json"
            observations.write_text(json.dumps({"original": {"repeat": PHRASES[1][1]},
                "export": {"repeat": MISSING_REPEAT}, "control": MISSING_REPEAT}))
            report = directory / "review.json"
            self.assertEqual(record_review(packet, observations, report), source)
            result = json.loads(report.read_bytes())
            self.assertEqual(result["authorship"], "not_verified")
            self.assertEqual(result["original"]["repeat"], "match")
            self.assertEqual(result["export"]["repeat"], "mismatch")
            self.assertEqual(result["export"]["number"], "not_assessed")
            self.assertEqual(result["packet_sha256"], sha256_file(packet / "packet.json"))
            self.assertEqual(result["missing_repeat_control"], "mismatch")
            self.assertIs(result["negative_control_matches_actual_input"], True)
            (packet / "control.wav").write_bytes(b"x" * files["control.wav"]["size_bytes"])
            absent = directory / "no-report.json"
            with self.assertRaisesRegex(EvidenceError, "BYTES_CHANGED"):
                record_review(packet, observations, absent)
            self.assertFalse(absent.exists())

    def scene(self):
        return _scene({key: {"sample_count": 39999, "sample_rate": 16000,
                             "speech": {"utterances": [{"start_sample": 0, "end_sample": 39999}]}}
                       for key, _ in PHRASES})

    def test_short_revision_moves_one_frame_only_into_declared_adjacent_quiet(self):
        final, _ = self.scene()
        held = _held_edit(final)
        for key in ("shots", "duration_policy"):
            self.assertEqual(held[key], final[key])
        self.assertEqual(held["timeline"]["video"], final["timeline"]["video"])
        self.assertEqual(held["timeline"]["audio"][:-2], final["timeline"]["audio"][:-2])
        self.assertEqual(held["audio"][:-2], final["audio"][:-2])
        before, after = [edit["timeline"]["audio"][-2:] for edit in (held, final)]
        self.assertEqual(before[0]["duration_frames"] + 1, after[0]["duration_frames"])
        self.assertEqual(before[1]["duration_frames"] - 1, after[1]["duration_frames"])
        self.assertEqual(before[1]["start_frame"] + 1, after[1]["start_frame"])
        self.assertEqual(before[1]["start_frame"] + before[1]["duration_frames"], 450)
        self.assertEqual(after[1]["start_frame"] + after[1]["duration_frames"], 450)
        self.assertEqual([row["text"] for row in held["audio"]], [row["text"] for row in final["audio"]])

    def test_expected_native_timecodes_are_half_open_and_not_inferred_from_cues(self):
        manifest, cuts = self.scene()
        assets = {key: "native-" + key for key, _ in PHRASES}
        native = {key: {"sample_count": 39999, "sample_rate": 16000,
                       "speech": {"utterances": [{"start_sample": 0, "end_sample": 39999}]}} for key, _ in PHRASES}
        report = {"segments": [{"asset_id": key, "asset_revision_id": assets[key], "sample_rate": 16000,
                                 "sample_count": 39999} for key, _ in PHRASES]}
        expected = [(2000, 4499), (5100, 7599), (8100, 10599)]
        timeline = {"video": manifest["timeline"]["video"], "captions": [
            {"asset_id": key, "text": phrase, "start_ms": start, "end_ms": end}
            for (key, phrase), (start, end) in zip(PHRASES, expected, strict=True)]}
        listening = _verify_phrase_windows(manifest, cuts, timeline, report, native, assets)
        self.assertEqual([(p["export_start_ms"], p["export_end_ms"]) for p in listening], expected)
        timeline["captions"][-1]["end_ms"] += 1
        with self.assertRaisesRegex(EvidenceError, "TIMECODES"):
            _verify_phrase_windows(manifest, cuts, timeline, report, native, assets)

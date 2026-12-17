"""Numeric #87 comparator fixtures only: no runtime evidence is produced here."""
from dataclasses import replace
import unittest

from cutline.v3.hard_cut_final_evidence import (
    BoundaryMarker, CandidateSubject, FinalEvidenceResult, FinalExportExpectation,
    NativeFinalObservation, NativeMarkerProof, NativeWaveformProof, verify_hard_cut_final,
)


def _fixture(*, tail=0, silent=False):
    # Separate illustrated candidates: a stream's PCM digest cannot survive a
    # different decoded sample extent or a switch from speech to silence.
    n = 3 if silent else 4 if tail else 2
    subject = CandidateSubject(f"run_{n}", f"attempt_{n}", str(n) * 64, "b" * 64, str(n + 4) * 64, 42)
    raw_sha, wav_sha, vtt_sha = ("1", "2", "3") if silent else ("d", "e", "f")
    audio_policy = "fully_silent" if silent else "external_narration"
    expected = FinalExportExpectation(subject, (100, 1, 349), raw_sha * 64, wav_sha * 64, vtt_sha * 64, audio_policy)
    markers = tuple(BoundaryMarker(frame * 512, slot) for frame, slot in (
        (0, 0), (99, 0), (100, 1), (101, 2), (449, 2),
    ))
    samples = 720_000 + tail
    audio = NativeWaveformProof(subject, raw_sha * 64, str(n) * 64, samples,
                                "declared_silence_verified" if silent else "pinned_waveform_verified")
    observed = NativeFinalObservation(
        subject, subject, True, True, "h264", "yuv420p", (720, 1280), (1, 1), (1, 1, 0), (1, 15_360),
        tuple(i * 512 for i in range(450)), 512, NativeMarkerProof(subject, markers), "aac", 48_000, 2,
        0, "continuous", samples, raw_sha * 64, wav_sha * 64, vtt_sha * 64,
        audio, str(n) * 64, 0 if silent else 400,
    )
    return expected, observed


class HardCutFinalEvidenceTests(unittest.TestCase):
    def _expect(self, expected, observed, status, reason):
        self.assertEqual(verify_hard_cut_final(expected, observed), FinalEvidenceResult(status, reason))

    def test_numerically_matched_facts_have_no_publication_verdict(self):
        wanted, measured = _fixture()
        self._expect(wanted, measured, "matched", "bounded_synthetic_facts_only")
        wanted, measured = _fixture(tail=1_024)
        self._expect(wanted, measured, "matched", "bounded_synthetic_facts_only")

    def test_same_size_bytes_run_attempt_receipt_and_recipe_cannot_be_replayed(self):
        wanted, measured = _fixture()
        for fields in ({"candidate_sha256": "1" * 64}, {"run_id": "run_3"}, {"attempt_id": "attempt_3"},
                       {"receipt_sha256": "3" * 64}, {"recipe_sha256": "3" * 64}, {"candidate_bytes": 43}):
            changed = replace(wanted.subject, **fields)
            with self.subTest(fields=fields):
                self._expect(wanted, replace(measured, before=changed), "fail", "candidate_binding")
                self._expect(wanted, replace(measured, after=changed), "fail", "candidate_binding")

    def test_incomplete_decode_or_missing_clock_holds(self):
        wanted, measured = _fixture()
        self._expect(wanted, None, "hold", "native_subject_unavailable")
        for changes in ({"video_complete": False}, {"audio_complete": False}, {"video_complete": 1}):
            self._expect(wanted, replace(measured, **changes), "hold", "incomplete_decode")
        self._expect(wanted, replace(measured, last_frame_duration_ticks=None), "hold", "clock_unavailable")

    def test_clock_and_boundary_negatives_detect_same_duration_corruption(self):
        wanted, measured = _fixture()
        pts = measured.presentation_ticks
        self._expect(wanted, replace(measured, presentation_ticks=pts[:100] + (pts[99],) + pts[101:]),
                     "fail", "presentation_clock")
        self._expect(wanted, replace(measured, last_frame_duration_ticks=511), "fail", "exclusive_video_end")
        self._expect(wanted, replace(measured, marker_proof=None), "hold", "boundary_unavailable")
        proof = measured.marker_proof
        markers = proof.samples
        for i in (0, 2, 4):
            bad = replace(markers[i], slot_ordinal=(markers[i].slot_ordinal + 1) % 3)
            self._expect(wanted, replace(measured, marker_proof=replace(proof, samples=markers[:i] + (bad,) + markers[i + 1:])),
                         "fail", "boundary_content")
        bad_clock = replace(markers[2], presentation_tick=512 * 101)
        self._expect(wanted, replace(measured, marker_proof=replace(proof, samples=markers[:2] + (bad_clock,) + markers[3:])),
                     "hold", "boundary_unavailable")

    def test_valid_subproofs_from_another_candidate_or_decode_cannot_be_spliced(self):
        wanted, measured = _fixture()
        other = replace(wanted.subject, attempt_id="attempt_4")
        self._expect(wanted, replace(measured, marker_proof=replace(measured.marker_proof, subject=other)),
                     "fail", "boundary_candidate_binding")
        waveform = measured.waveform_proof
        for changed in (replace(waveform, subject=other), replace(waveform, decoded_pcm_sha256="3" * 64),
                        replace(waveform, reference_pcm_sha256="4" * 64),
                        replace(waveform, decoded_samples_per_channel=719_999)):
            self._expect(wanted, replace(measured, waveform_proof=changed), "fail", "waveform_candidate_binding")

    def test_exact_audio_and_vtt_bindings_and_sound_coverage(self):
        wanted, measured = _fixture()
        for key in ("pcm_sha256", "wav_sha256", "vtt_sha256"):
            self._expect(wanted, replace(measured, **{key: "1" * 64}), "fail", "mix_or_sidecar_binding")
        for changes in ({"audio_samples": 719_999}, {"audio_samples": 721_025}, {"audio_first_sample": 1},
                        {"audio_clock": "discontinuous"}):
            self._expect(wanted, replace(measured, **changes), "fail", "audio_coverage")
        self._expect(wanted, replace(measured, audio_clock="unavailable"), "hold", "audio_clock_unavailable")
        self._expect(wanted, replace(measured, waveform_proof=replace(measured.waveform_proof, outcome="signal_present")),
                     "hold", "waveform_unavailable")
        self._expect(wanted, replace(measured, waveform_proof=replace(measured.waveform_proof, outcome="mismatch")),
                     "fail", "audio_waveform")
        self._expect(wanted, replace(measured, decoded_peak=1), "fail", "missing_narration")
        silent = replace(wanted, audio_policy="fully_silent")
        self._expect(silent, measured, "fail", "unexpected_audio")
        silent, quiet = _fixture(silent=True)
        self._expect(silent, quiet, "matched", "bounded_synthetic_facts_only")

    def test_profile_and_envelopes_are_bounded(self):
        wanted, measured = _fixture()
        self._expect(replace(wanted, slot_frames=(1, 1800)), measured, "hold", "expectation_unavailable")
        self._expect(replace(wanted, slot_frames=(True, 1)), measured, "hold", "expectation_unavailable")
        self._expect(wanted, replace(measured, stream_counts=(1, 1, 1)), "fail", "stream_profile")
        self._expect(wanted, replace(measured, audio_rate=44_100), "fail", "audio_profile")
        self._expect(wanted, replace(measured, decoded_peak=32_767), "fail", "audio_clipping")

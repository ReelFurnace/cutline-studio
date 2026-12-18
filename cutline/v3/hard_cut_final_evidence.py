"""Pure #87 cross-check of native observations for the synthetic hard-cut profile.

No decoder, caller admission, worker, publication or creative verdict. The
future scoped caller must independently obtain all subjects/observations from
one private candidate and the saved attempt, not accept this model over a route.
"""
from dataclasses import dataclass
from itertools import accumulate
import re


_CLOCK = 15_360
_TICKS_PER_FRAME = _CLOCK // 30
_SAMPLES_PER_FRAME = 1_600
_AAC_TAIL = 1_024
_MAX_FRAMES = 1_800
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:-]{0,127}\Z")


@dataclass(frozen=True)
class CandidateSubject:
    run_id: str
    attempt_id: str
    receipt_sha256: str
    recipe_sha256: str
    candidate_sha256: str
    candidate_bytes: int


@dataclass(frozen=True)
class FinalExportExpectation:
    subject: CandidateSubject
    slot_frames: tuple[int, ...]
    assembled_pcm_sha256: str
    wav_sha256: str
    vtt_sha256: str
    audio_policy: str


@dataclass(frozen=True)
class BoundaryMarker:
    presentation_tick: int
    slot_ordinal: int


@dataclass(frozen=True)
class NativeMarkerProof:
    subject: CandidateSubject
    samples: tuple[BoundaryMarker, ...]


@dataclass(frozen=True)
class NativeWaveformProof:
    subject: CandidateSubject
    reference_pcm_sha256: str
    decoded_pcm_sha256: str
    decoded_samples_per_channel: int
    outcome: str


@dataclass(frozen=True)
class NativeFinalObservation:
    before: CandidateSubject
    after: CandidateSubject
    video_complete: bool
    audio_complete: bool
    video_codec: str
    pixel_format: str
    dimensions: tuple[int, int]
    sample_aspect_ratio: tuple[int, int]
    stream_counts: tuple[int, int, int]
    video_time_base: tuple[int, int]
    presentation_ticks: tuple[int, ...]
    last_frame_duration_ticks: int | None
    marker_proof: NativeMarkerProof | None
    audio_codec: str
    audio_rate: int
    audio_channels: int
    audio_first_sample: int
    audio_clock: str
    audio_samples: int
    pcm_sha256: str
    wav_sha256: str
    vtt_sha256: str
    waveform_proof: NativeWaveformProof | None
    decoded_pcm_sha256: str
    decoded_peak: int


@dataclass(frozen=True)
class FinalEvidenceResult:
    status: str
    reason: str


def _sha(value):
    return type(value) is str and len(value) == 64 and _SHA.fullmatch(value) is not None


def _identifier(value):
    return type(value) is str and len(value) <= 128 and _ID.fullmatch(value) is not None


def _subject(subject):
    return (type(subject) is CandidateSubject and _identifier(subject.run_id) and _identifier(subject.attempt_id)
            and all(_sha(getattr(subject, name)) for name in ("receipt_sha256", "recipe_sha256", "candidate_sha256"))
            and type(subject.candidate_bytes) is int and 0 < subject.candidate_bytes <= (1 << 63) - 1)


def _same_ints(value, expected):
    return (type(value) is tuple and len(value) == len(expected)
            and all(type(x) is int for x in value) and value == expected)


def _same_text(value, expected):
    return type(value) is str and value == expected


def _boundary_expectations(slot_frames):
    """Return ordered unique first/last frames of each slot, including cut neighbors."""
    rows = []
    start = 0
    for ordinal, stop in enumerate(accumulate(slot_frames)):
        rows.append(BoundaryMarker(start * _TICKS_PER_FRAME, ordinal))
        if stop - start > 1:
            rows.append(BoundaryMarker((stop - 1) * _TICKS_PER_FRAME, ordinal))
        start = stop
    return tuple(rows)


def verify_hard_cut_final(expected, observed):
    """Classify integrity facts for one bounded, synthetic hard-cut candidate.

    The observer strictly decodes the same bytes it rehashes before and after.
    Marker classifications and waveform matches must come from independent
    native observations of the subject, never from the expected slot/PCM values.
    'matched' deliberately does not mean promoted/approved, and unknown facts
    remain on hold. A valid serialized record is not authority to produce a
    result; the function is internal to a future trusted observer.
    """
    hold, fail = ("hold", "fail")
    result = FinalEvidenceResult
    if (type(expected) is not FinalExportExpectation or not _subject(expected.subject)
            or type(expected.slot_frames) is not tuple or not 2 <= len(expected.slot_frames) <= 5
            or any(type(n) is not int or not 1 <= n <= _MAX_FRAMES for n in expected.slot_frames)
            or not all(_sha(d) for d in (expected.assembled_pcm_sha256, expected.wav_sha256, expected.vtt_sha256))
            or type(expected.audio_policy) is not str
            or expected.audio_policy not in ("fully_silent", "external_narration")):
        return result(hold, "expectation_unavailable")
    frames = sum(expected.slot_frames)
    if frames > _MAX_FRAMES:
        return result(hold, "expectation_unavailable")

    if type(observed) is not NativeFinalObservation or not all(_subject(s) for s in (observed.before, observed.after)):
        return result(hold, "native_subject_unavailable")
    if observed.before != expected.subject or observed.after != expected.subject:
        return result(fail, "candidate_binding")
    if observed.video_complete is not True or observed.audio_complete is not True:
        return result(hold, "incomplete_decode")

    if not _same_ints(observed.stream_counts, (1, 1, 0)):
        return result(fail, "stream_profile")
    if (not _same_text(observed.video_codec, "h264") or not _same_text(observed.pixel_format, "yuv420p")
            or not _same_ints(observed.dimensions, (720, 1280))
            or not _same_ints(observed.sample_aspect_ratio, (1, 1))
            or not _same_ints(observed.video_time_base, (1, _CLOCK))):
        return result(fail, "video_profile")
    ticks = observed.presentation_ticks
    tail = observed.last_frame_duration_ticks
    if (type(ticks) is not tuple or len(ticks) > _MAX_FRAMES + 1 or any(type(x) is not int for x in ticks)
            or type(tail) is not int or tail <= 0):
        return result(hold, "clock_unavailable")
    if len(ticks) != frames or any(t != i * _TICKS_PER_FRAME for i, t in enumerate(ticks)):
        return result(fail, "presentation_clock")
    if ticks[-1] + tail != frames * _TICKS_PER_FRAME:
        return result(fail, "exclusive_video_end")

    boundary = _boundary_expectations(expected.slot_frames)
    proof = observed.marker_proof
    if type(proof) is not NativeMarkerProof or not _subject(proof.subject):
        return result(hold, "boundary_unavailable")
    if proof.subject != expected.subject:
        return result(fail, "boundary_candidate_binding")
    markers = proof.samples
    if (type(markers) is not tuple or len(markers) != len(boundary)
            or any(type(m) is not BoundaryMarker or type(m.presentation_tick) is not int
                   or type(m.slot_ordinal) is not int for m in markers)
            or any(m.presentation_tick != wanted.presentation_tick for m, wanted in zip(markers, boundary, strict=True))):
        return result(hold, "boundary_unavailable")
    if markers != boundary:
        return result(fail, "boundary_content")

    if not all(_sha(d) for d in (observed.pcm_sha256, observed.wav_sha256,
                                 observed.vtt_sha256, observed.decoded_pcm_sha256)):
        return result(hold, "audio_or_sidecar_binding_unavailable")
    if (observed.pcm_sha256, observed.wav_sha256, observed.vtt_sha256) != (
            expected.assembled_pcm_sha256, expected.wav_sha256, expected.vtt_sha256):
        return result(fail, "mix_or_sidecar_binding")
    if (not _same_text(observed.audio_codec, "aac") or type(observed.audio_rate) is not int or observed.audio_rate != 48_000
            or type(observed.audio_channels) is not int or observed.audio_channels != 2):
        return result(fail, "audio_profile")
    if _same_text(observed.audio_clock, "discontinuous"):
        return result(fail, "audio_coverage")
    if (not _same_text(observed.audio_clock, "continuous")
            or type(observed.audio_first_sample) is not int or type(observed.audio_samples) is not int):
        return result(hold, "audio_clock_unavailable")
    samples = frames * _SAMPLES_PER_FRAME
    if observed.audio_first_sample != 0 or not samples <= observed.audio_samples <= samples + _AAC_TAIL:
        return result(fail, "audio_coverage")
    if type(observed.decoded_peak) is not int or not 0 <= observed.decoded_peak <= 32_768:
        return result(hold, "audio_signal_unavailable")
    if observed.decoded_peak >= 32_767:
        return result(fail, "audio_clipping")
    waveform = observed.waveform_proof
    if (type(waveform) is not NativeWaveformProof or not _subject(waveform.subject)
            or not _sha(waveform.reference_pcm_sha256) or not _sha(waveform.decoded_pcm_sha256)
            or type(waveform.decoded_samples_per_channel) is not int or type(waveform.outcome) is not str):
        return result(hold, "waveform_unavailable")
    if (waveform.subject != expected.subject or waveform.reference_pcm_sha256 != expected.assembled_pcm_sha256
            or waveform.decoded_pcm_sha256 != observed.decoded_pcm_sha256
            or waveform.decoded_samples_per_channel != observed.audio_samples):
        return result(fail, "waveform_candidate_binding")
    if waveform.outcome == "mismatch":
        return result(fail, "audio_waveform")
    if expected.audio_policy == "fully_silent":
        if observed.decoded_peak > 1:
            return result(fail, "unexpected_audio")
        wanted = "declared_silence_verified"
    else:
        if observed.decoded_peak <= 1:
            return result(fail, "missing_narration")
        wanted = "pinned_waveform_verified"
    if waveform.outcome != wanted:
        return result(hold, "waveform_unavailable")
    return result("matched", "bounded_synthetic_facts_only")

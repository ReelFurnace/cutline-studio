# #82: native-sample caption timing, offline qualification

This is an explicit, internal fixture qualification. The trusted compiler
call `compile_pinned_speech(..., caption_evidence=True)` creates a new
`offline-compiler-speech-caption-1` revision and writes the exact method to
the immutable timeline request. An ordinary `Worker` with default offline
handlers honors the saved pin, including after a restart before the timeline
is compiled. Older readers hold the unsupported revision instead of silently
discarding that contract. An absent choice still uses #81's original compiler,
graph and behavior; existing completed #81 timelines keep their original
serializer, and no application form, live model, priced plan or settings
selection opts in.

## Evidence contract

- First use the existing verified-source placement, media and 30 fps rules.
  Native PCM is never cropped, made faster, rerecorded, or bought again here.
  The exact `asset_revision_id`, WAV checksum, pinned request and transcript
  SHA-256, decoded native sample count/rate, utterance IDs and evidence method
  bind each measured segment to the admission record independently of shots.
- Source offsets are integer native samples. An utterance maps to output
  seconds as `audio_start_frame / 30 + source_sample / sample_rate`.
  WebVTT displays inclusive start/exclusive end millisecond windows. Start is
  ceiled and end floored; each boundary moves inward by less than 1 ms.
  Adjacent rational endpoints therefore never overlap or extend past the source.
  Output-safe VTT settings are explicit (line 76%, centered, width 80%); clean
  MP4 does not burn captions in. Literal text is escaped as WebVTT text.
- Confidence is categorical: `verified_fixture_window` means exact original
  source/request, contiguous ordered windows, a 16 kHz PCM signal above the
  fixture threshold of 64 absolute sample units, verified digital silence in
  the original declared join, and readable presentation limits. It does not
  mean the text was recognized in the waveform. Word alignment and audible
  transcript comparison stay unassessed: no invented word time, ASR score
  or subjective quality. Unverified joins/IDs/coverage, unreadable captions,
  or absent activity yield an inconclusive caption track. Completely verified
  *other* source segments may remain as an explicitly labeled partial preview,
  but never as an approved complete track; a failed segment contributes no cues.
- Readability envelope: at most two 42-code-point lines, at least 500 ms dwell,
  at most 22 displayed characters per second. Preserve punctuation, repetitions
  and Unicode text; whitespace may be wrapped. A single long utterance outside
  the envelope is inconclusive, not split into invented acoustic offsets.
- Floor/ceil edit tolerance uses the original 30 fps rule: the placement may
  extend up to one frame after the complete decoded segment, but never cut a
  sample. A shorter slot is `SPEECH_WINDOW_SHORT`; excess unexplained
  placement time is `SPEECH_WINDOW_EXTRA_SILENCE`. More than 500 ms after the
  last above-threshold sample *inside* a native fixture utterance is
  `SPEECH_UNEXPLAINED_TAIL`. These are local holds, not retry permissions.
  For the current opted-in local timeline attempt, the existing run hold text
  shows planned frames, the independently verified shortfall or excess in
  milliseconds, and the frame count needed for the original take. The worker
  passes a private typed witness; within its existing claim transaction the
  store checks the admitted scope/graph, original speech request, retained
  asset and complete bounded WAV bytes. The details apply only to this
  attempt; invalid, foreign, cancelled, historical or unavailable evidence
  falls back to the original safe hold. Node and event history keep generic
  text. No API fields, provider/transport behavior, speech retiming or
  automatic retries are added.
- The completed timeline asset retains the report in its immutable measured
  metadata, bound to the exact execution and timeline digests. Its report
  checksum is carried through export verification. The final evidence labels
  delivery as complete, partial preview, inconclusive or intentionally silent
  (not applicable), binds that decision to the exact sidecar revision and
  checksum, and verifies the sidecar's immutable metadata. Reload checks the stored
  source/request/utterance proof against immutable inputs, cue text/windows and
  the persisted caption status without mutating retained evidence or synthesizing.
  A technical MP4 success is not caption quality or production acceptance.
- Opted-in final export verification also checks actual decoded 48 kHz stereo
  AAC against the pinned original. It tests the positive normalized waveform
  agreement of strong 50 ms native windows (fourfold decimation, mean centered,
  correlation ≥0.60 and at least 1/16 of source energy), within a maximum
  offset of ±4 ms, and looks for unexpected signal inside explicit silence
  (30 ms codecs/transition guard at either edge). The report records verified
  blocks, first/final sampled source offsets and observed offset. Weak or
  sub-10ms windows do not carry an assertion; a segment with no robust window
  holds as timing inconclusive. This detects sustained dropped/shifted
  content in the fixture and is not an exact waveform reproduction, a speech
  intelligibility test, detection of every short/local omission, or proof
  of acoustically distinguishing identical periodic sections.

## Exact fixture and verification

A 39,600-sample take at 16 kHz is 2.475 s. It starts at frame 300 (10.000 s)
and crosses visual cuts at frames 315, 336, and 360. The VTT ends at
12.475 s; a 75-frame slot adds 25 ms of accounted-for frame rounding.
A 74-frame slot cuts 8.333 ms; a 76-frame slot adds 58.333 ms. Both hold.
An adjacent window test starts at frame 1 and shows 34–1033 ms and 1034–2033 ms,
which cannot overlap. A two-utterance source preserves the 200 ms pinned join.

`tests/test_v3_pinned_caption_alignment.py` exercises the file-backed V3 worker.
In the hosted media fixture, known fake-speech PCM goes through the actual moving
video/FFmpeg/AAC renderer after a fresh worker restart. The test compares stored source windows and VTT with measured activity in the
decoded export around speech boundaries and cuts; deterministic negatives
remove 200 ms of speech while preserving total length, or shift it by 100 ms.
The new trusted ReviewService path creates and reopens sessions for
complete, partial and silent fixtures; the latter two use synthetic video
identities to focus on authorization/binding rather than renderer acceptance. This is a calibrated signal, not proof that
any real words are audible. The existing #81 Flite smoke and legacy #82
transcript-binding coverage remain separate. Setting
`CUTLINE_PINNED_CAPTION_EVIDENCE_DIR` to a new isolated path retains the MP4,
VTT, timeline, alignment report, and verification report. Default tests use
temporary paths. Verify's existing offline evidence artifact is unchanged;
the development evidence job also creates and uploads the separate Flite
listening artifact described below.

Hosted Verify's development evidence job separately prepares a genuine
provider-free Flite take for “Hello, the morning light is here. We close
with one last word, goodbye.” It binds the original native artifact once,
restarts before the timeline, renders real FFmpeg and retains
`offline-pinned-caption-<run>-<attempt>-<sha>` with MP4, original WAV, VTT,
alignment and verification JSON, and an exact-source/checksum/first-and-last
word listening sheet. A render hold can log an allowlisted fixture cause code
without printing tool diagnostics, workspace paths or source data.
“Hello” and “goodbye” are intended words to check by
ear, not a claim that signal correlation verified the words or pronunciation.

Tests are authored for exact hosted Verify, not reported as passed here.
None of these claims qualifies provider speech, language-model correctness,
semantic quality, staging or production.

## Public review UI follow-up (not part of this opt-in)

The existing V3 `V3API.run` export list exposes `_captions` by existence;
`web/review.js::media` and `web/director.js` then label all saved VTTs as
downloadable caption tracks. Existing default runs can already contain early
valid cues plus a later inconclusive segment. The server review guard at
`cutline/v3/review_service.py::_binding` only makes caption acceptance available
when nonempty cues have `measured_utterance_windows` status; preserve this.
The scoped reader now understands the private #81 execution and proof-selected
VTT, but the legacy UI still needs its own presentation work. The pre-change
ReviewService source is retained byte-exact for historical native and cf460ca
readers; unchanged historical bindings do not gain new delivery fields.

Give review UI/DTO its own targeted follow-up. Project a structured coverage
state only after trusted reads bind the completed run and the exact caption
revision/checksum to its measured timeline and verification. Classify old
exports from their existing authoritative timeline + VTT match, not from the
mere presence of a VTT, and leave historical saved review binding bytes intact.
The renderer can then distinguish complete captions, a partial preview, no
verified captions and intentionally silent (no captions applicable); the clean
MP4 and ordinary technical evidence remain usable in all four cases that pass
technical validation. When evidence is missing or stale, do not call it
complete. Require exact revision mismatch/partial/silent playback tests. The
current API file is also pinned by native lifecycle regression evidence, so do
not edit it without retaining that independent source proof.

## Hosted whole-phrase and placement-correction packet

Verify also retains a separate `offline-caption-phrase-packet-*` artifact of
known Flite takes and an actual MP4. The earlier single-take fixture and
`offline-pinned-caption-*` artifact are unchanged. Its historical
first/last-word approval does not apply to this different take or imply
whole-phrase agreement.

- The first phrase crosses three distinct cuts. Two independently synthesized
  later phrases sit on one long shot with a declared quiet interval between
  them. A reviewer uses `listen-first.json` for the exact export intervals
  and the original WAV sample windows. The tool calculates those intervals
  from the direct native measurements and edit positions, checks the actual
  stored cue clocks, checks the exported VTT bytes, and confirms that Review
  opened the proof-selected sidecar from the technically verified export.
- Before rendering that packet, a separate same-workspace edit places the
  last phrase in a slot one frame short. The planning measurement is never
  bound as the final phrase: the held Worker's genuine same-run Flite producer
  must save the original WAV and persist the visible measured shortfall without
  creating a timeline or MP4. The corrected edit always reuses that produced
  take, not the independent calibration take. A failed witness logs bounded
  frame counts, known state/code and artifact presence, never raw diagnostics.
  A second explicitly constructed **offline fixture** moves one frame
  from the adjacent declared ending silence back to the phrase; it reuses the
  original same-scope shot and WAV revisions, restarts before timeline
  compilation, and never mutates or resumes the held run. The clean MP4 must
  then pass the existing sampled AAC verification. This is evidence for a
  bounded placement-only correction a reviewer can choose. It is **not** a
  new product retiming action, automatic adjustment, silence donor policy for
  arbitrary plans, time stretch, or retry permission.
- Listen to the originals and export first with captions off. Transcribe the
  separate `control.wav` too; it is a different actual Flite take
  and never substituted into the export or represented as the original. Only
  then use `reference.json` and `captions.vtt` to compare. The control must
  differ from its repeated-word reference. Case, whitespace and punctuation
  are presentation differences; `1,024` / `1024` / “one thousand twenty-four”
  are explicitly equivalent in this English fixture. Missing, additional or
  reordered words (including repeating “go”) are lexical mismatches. A blank
  or unintelligible observation is **not assessed**, not a match. Score raw
  versus expected and export versus expected separately with
  `compare_observations`; sampled waveform success is not a lexical score.
- `packet.json` records the exact Git identity and SHA-256/size for all files;
  `caption-evidence.json` and `verification.json` pin measured/review evidence.
  The submitted listening comparison must cite that packet and its exact
  sources. No observations are fabricated and no ownership/independence is
  inferred. Old review bindings and runtime source readers are unchanged.

To record the scores without modifying the packet, fill the `observations`
object from the listening sheet and save **just that object** as a separate
JSON file. Use null for anything not understood.

```sh
python tools/v3_caption_phrase_packet.py --review-packet /path/to/unpacked-packet \
  --observations /path/to/observations.json --output /path/to/new-review.json
```

The command checks every packet file's published size and digest, returns
separate original and export scores, and checks whether the missing-word
control actually matched the control's intended shorter phrase. It does not
authenticate the reviewer, auto-approve the run, or mark a missing or
incorrect observation as a pass.

# #82: bind measured caption windows to pinned text

## Scope and confirmed defect
Base: `da5daf2e9cab59117173eeb7daf9e979367faca8`.
At `cutline/v3/timeline.py::_caption_cues`, a valid outer SHA256 for
`This is not safe.` previously allowed cue text `This is safe.` and returned
`measured_utterance_windows`. The hash authenticated the supplied transcript
identity, not correspondence of the separately stored cue strings.

The authoritative compile caller is `compile_timeline`: it passes
`definition["text"]` from the pinned manifest and alignment from the resolved,
checksum-verified audio asset. The offline worker calls it with
`context.revision.manifest`; timing revisions likewise compile their explicit
manifest and retained assets. No request, asset, timeline, or response schema
changes are needed.

## Narrow correction
Before emitting any cue, compare the complete ordered sequence of non-whitespace
tokens from every cue with the pinned transcript. Explicit wrapping/spacing may
differ, matching the existing caption presentation policy. Case, punctuation,
Unicode code points, numbers, order, negations, and repeated words must match
exactly. No case folding, punctuation removal, Unicode normalization, stemming,
or deduplication is performed. Empty/non-string cues or unavailable/invalid
transcript text produce the existing empty `inconclusive` result.

Missing, added, reordered, duplicated or partially altered cues cannot inherit
the outer transcript hash. Comparison is across the full cue sequence, not
one whole transcript per cue: multiple utterances and cross-cut narration remain
valid. This is not a word-timing algorithm and does not change audio samples,
source rate, edit duration, cue timestamps, line length, dwell or rounding policy.

## Meaning of the hold
`inconclusive` prevents the measured-caption-evidence claim. The existing render
path can still produce a clean video and a WebVTT header without cues; its
`technical_status=pass` means decode/profile checks, **not caption acceptance**.
The review binding exposes caption evidence only when cues exist and status is
`measured_utterance_windows`; missing/inconclusive evidence cannot qualify a
caption pass. No regeneration, retry or ASR is introduced.

An explicit silence source remains `not_applicable` with no captions. The V3
manifest has no caption-enabled/disabled compilation field: captions are a
sidecar, not burnt into the clean export. Player visibility controls and the
separate legacy caption-export code are unchanged. Disabling display is not
permission to label mismatched evidence verified.

## Evidence and limitations
The focused test module reproduces omitted negation; dropped, inserted, reordered
and duplicated cues/words; punctuation/case/Unicode changes; invalid/missing
transcript; wrong digest; and malformed cue types. Positive cases preserve
multiple utterances, literal Unicode, numbers, repeated words, wrapping and
markup/filter-looking literal text.

Its actual-source regression synthesizes local fixture speech, ingests immutable
source bytes and metadata through AssetStore, then changes only declared cue
metadata in a separate revision. The valid compilation has measured windows;
the mismatch has no cues and is inconclusive. PCM bytes, sample rate, placements
and duration remain identical apart from the deliberately new source revision.
It recompiles/reloads deterministically and actually renders/decodes a 450-frame
720x1280 MP4 with 48 kHz stereo audio. The export verifier reports caption
inconclusive, zero cues and no word alignment. Fixture accounting contains zero
legacy runs/budget records; socket creation is forbidden.

Run from the repository root with the pinned Python environment:
```
PYTHONPATH=tests python -m unittest test_v3_caption_transcript -v
PYTHONPATH=tests python -m unittest test_v3_media -v
```
Set `CUTLINE_CAPTION_TEST_EVIDENCE_DIR` to an isolated directory to retain the
actual MP4, manifest, compiled timeline, WebVTT and verification report.

**Separate unresolved boundary:** `validate_timeline` / `read_timeline` and the
standalone export verifier receive a saved compiled timeline, not independently
trusted manifest text. They cannot retroactively establish correspondence for
legacy saved captions from a digest alone. This patch does not silently rewrite
old artifacts or claim to revalidate them; a future caller must supply pinned
source authority before making that stronger claim.

Text correspondence and measured utterance windows do not establish what the
voice actually said, pronunciation, word alignment, human readability/retention,
or delivered semantic accuracy. No paid provider, production, browser or full
application acceptance is claimed. #82 remains open for its broader criteria.

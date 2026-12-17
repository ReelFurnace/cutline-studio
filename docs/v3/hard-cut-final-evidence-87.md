# Offline synthetic hard-cut evidence predicate (#87)

This is a pure comparator for #86's two-to-five-clip, 30fps hard-cut profile.
It does not replace the synthetic mixed-transition witness or general export
validation. No native command, storage, API, worker, provider or release path
calls it. The included inputs are numeric examples, not captured native results.

## Evidence the scoped observer must produce

- Reopen the current producer attempt's saved receipt and recipe; calculate the
  MP4 digest and size independently before and after strict video/audio decode
  in private scratch. Match the whole record to the same retained candidate.
  Never infer the current attempt from file names, the latest result, or equal
  bytes. Distinct attempts can legitimately generate identical MP4s.
- Observe the exact H.264 profile, 30fps zero-origin PTS, and the exclusive
  video end using the actual last-frame duration. Collect first and last
  marker observations of every slot, with distinct calibrated source markers
  around each cut; the observed slot must come from decoded pixels, not the
  recipe. The marker proof must carry the same full candidate subject. A
  one-frame slot contributes one checked frame. This marker claim
  covers only checked samples and does not generalize to unmarked footage.
- Independently verify the exact input PCM/WAV and retained VTT sidecar bytes.
  Verify continuous frame/sample timestamps after priming (no gaps or
  overlaps, zero origin) and 0 to 1024 additional samples at the tail. The
  waveform proof must carry the same candidate subject, independently
  measured reference/decoded PCM digests, and actual decoded sample count.
  Check the pinned waveform for planned speech; check the whole track for
  declared silence.
  Peaks/sound presence alone are not waveform verification. The expected
  PCM hash is not a hash of the decoded lossy AAC or its input WAV wrapper.
- Missing observations hold; mismatched known facts fail. A matched comparator
  result establishes bounded fixture evidence only. Consumer ownership, rights,
  native clock observer integration, native calibrated observation, freshness,
  complete source validation and atomic publication are still separate work.
  This module grants no authority and creates no downloadable artifact.

Before wiring publication, add hosted end-to-end controls derived from an
actual candidate: swapped same-size bytes after decode, a wrong receipt with
identical media, shifted/missing start or tail, a neighboring-cut marker swap,
silent/padded narration, sidecar substitution and cancellation/resume. Preserve
previous approved artifacts when the new evidence is missing or fails.

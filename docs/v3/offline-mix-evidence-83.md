# #83: opt-in offline soundtrack measurements

The staged `cutline.v3.mix_evidence.inspect_scoped_offline_mix` entry point
accepts only a completed synthetic run inside an already-authorized
`AssetStore`. It never accepts a path, external media, arbitrary user
credentials, or a provider. It creates no run, revision, authorization, spend,
or approval and does not change the ordinary renderer, route, playback,
verification JSON, or replay behavior. It returns a standalone
`cutline.offline-mix-evidence.v1` report for a trusted offline QA caller to
retain separately. This is phased prep until #82 is integrated and QA clears it.

## What the report measures and binds

- Restored artifacts are bound to the exact completed run, execution digest,
  immutable timeline and source pins, and the existing passed technical
  verification. A scoped read snapshot binds final artifacts to their
  same-run producer and a completed local attempt for the same concrete
  request, with a second read after measurement. The report includes each
  producer request digest, not raw attempt IDs. The render is copied into
  bounded private scratch via the
  same exact-descriptor integrity check used by the offline measured editor.
  The current FFmpeg re-decodes the snapshot through the legacy validator.
  Its decoded audio callback observes the existing 48 kHz stereo s16
  soundtrack; no new gain, fade, retiming or PCM processing is applied.
- Half-open per-placement windows use the original 30 fps program clock
  (1,600 samples per output frame per channel). The report separates decoder
  AAC tail (up to the existing 1,024-sample bound) from program samples.
  Exact s16 sample peaks and milli-dBFS are reported for both channels, not
  intersample true peak. An all-zero channel has no finite dBFS value.
- A required narration span with no decoded signal holds; nonzero signal is
  explicitly not a transcript or a missing-word detector. On an opted-in
  #82 run the report links the old immutable waveform and caption evidence
  only after it revalidates. A legacy run still says speech timing
  `not_assessed`. Clipping is held by the existing validator.
- A fully silent program checks the existing all-sample tolerance of one s16
  count. In narrated exports, only interiors beyond a 30 ms edge guard on
  each side are tested for unintended sound (peak strictly below 256 s16
  counts on both channels). The checked bounds are reported; short interiors
  are explicitly not assessed. The guard protects AAC transitions and does
  not promise inaudibility.
- The installed FFmpeg [EBU R128 meter](https://ffmpeg.org/ffmpeg-filters.html#ebur128)
  measures integrated program loudness after excluding AAC tail. A strict
  bounded metadata reader requires continued 100 ms coverage. Integrated
  values are counted in milli-LUFS. Silent, below-gate and shorter-than-400 ms
  audio are unscored; decoder/tool errors and malformed meter output are
  holds rather than pass labels. The FFmpeg version and report digest are
  recorded. This is measurement, not normalization to a delivery target
  or creative/speech acceptance.

## Hosted acceptance and remaining scope

The hosted suite adds a real local-stereo meter check, controlled PCM
window failures and a completed-worker check against the existing narrated
and fully silent exports. Verify the original render, timeline and verification
hashes / run snapshot are unmodified, there are no budget writes, and native clip
sound stays muted. Recheck the EBU metadata coverage under native hosted FFmpeg;
different FFmpeg versions need not produce bit-for-bit equivalent encodings.

The staged [audio mix recipe](../../tests/fixtures/v3_audio_mix/acceptance_recipe_v1.json)
also specifies mixed-rate and dropped-tail controls, optional audio rights
cases, ducking, and same-source mix revisions. It is an unexecuted recipe,
not proof all those cases are implemented. This increment does not add
optional assets or a rights ingest/mix path, authorize native dialogue
or music, implement bounded fades/ducking or a user editor for mix
derivatives, establish a true-peak profile or target loudness, or prove
intelligibility, actual video/provider quality, or export acceptance.
Keep #83 open for whatever remains accepted in its scope. Do not
activate a new route from this synthetic evidence.

## Opt-in native decoded true peak

Pass `include_true_peak=True` to the existing private, read-only
`inspect_scoped_offline_mix` entry point for a v2 evidence report. With the flag
omitted the existing v1 report is unchanged. The meter runs on the authenticated
snapshot of the completed worker's MP4; FFmpeg decodes its native AAC without the
signed-16 conversion used for sample-peak and per-placement checks. The existing
scoped byte, provenance, technical-verification, and final snapshot checks
remain required. Nothing is written into the historical run or export.

The native meter trims by the exact program sample clock, discards AAC tail
samples, and adds meter-only zero samples to flush any incomplete final 100 ms
block and the oversampling filter. Its bounded per-channel true-peak trace
must cover the expected block sequence without regressions. The report stores
linear milli-scale readings and approximated milli-dBTP values derived from
FFmpeg's [three-decimal linear metadata](https://ffmpeg.org/doxygen/6.1/f__ebur128_8c_source.html).
A zero linear reading is below that meter's resolution, not a claim of absolute
silence. A rounded value at full scale is separated from a measured overage.
This exposes potential intersample/decoded overs, not proof that individual
raw samples clipped or that the narration is intelligible.

This is evidence, not an enforced target, a loudness normalizer, a mastering
guarantee, or a publish gate. Optional music/ambience, ducking, listening QA,
and live operation are unchanged.

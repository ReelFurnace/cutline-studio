# Private decoded AAC clock observation (#87)

This add-only math/parser slice accepts selected ffprobe *decoded audio frame*
JSON and sealed raw stereo s16le bytes. It does not open files, run tools, prove
a decoder completed, authorize a render, or emit an export verdict. Tests are
illustrative numeric data written for hosted CI, not captured native results.
The #253 rehearsal is unchanged and does not call this reader.

## Future private collector contract

- Own one sealed, closed candidate and its private attempt. Under the same
  deadline and private resource limits, obtain actual strict AAC decode to
  "verified.pcm" with no resample, rate/channel override, trim/padding or
  timestamp filter. Use the same selected audio stream and MOV edit-list
  behavior for the observation. Hash before all passes and after all passes,
  and independently seal and read the same raw PCM. A caller-provided hash or
  valid-looking JSON is not proof those passes ran or measured the same file.
- Bound the ffprobe bytes and raw read before allocation; clamp to both the
  attempt's own tighter limits and this reader's ceilings. Select stream a:0
  and request JSON with one stream's index, codec_type, codec_name,
  sample_rate, channels and time_base, plus each decoded audio frame's
  media_type, stream_index, pts and nb_samples. Optional reported
  best_effort_timestamp must agree with pts; it never substitutes for pts.
  Read the actual selected stream time base (1/48000 for this profile).
  Do not use packet positions, duration_ts, stream start_time, inferred
  timestamps, sorting, rebasing or indexed gap repair. If a native version
  doesn't expose decoded frames unambiguously after priming, hold.
- The reader requires the exact total decoded frame samples to agree with
  interleaved bytes and digest; it bounds script input bytes, frame rows and
  AAC-LC frame extent. Proven nonzero first PTS, gaps, overlap or out-of-order
  coverage are "discontinuous", with the observed first PTS retained.
  Missing/contradictory/malformed evidence raises a typed hold. No runtime
  capability is inferred from the numeric examples.
- The result supplies audio_codec, audio_rate, audio_channels,
  audio_first_sample, audio_clock, audio_samples, decoded_pcm_sha256 and
  decoded_peak for the future #87 final observation. Expected program length
  and AAC tail, clipping, waveform confidence, visual cut evidence, VTT,
  current producer/receipt and candidate binding remain independent checks.
  This reader cannot fabricate any of them.

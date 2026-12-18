# #87 real decoded AAC saturation evidence

The hosted-only fixture in `tests/test_v3_private_native_decoded_clipping.py`
uses the existing owner-private narrated worker and an actual local pinned Flite
take, exact measured timeline, real completed VTT, and moving sources with
separate native cut markers. It measures both the retained raw WAV and the
owned assembled pre-AAC reference as unclipped. It then intentionally inserts
floating gain into just the final FFmpeg AAC encode, without changing the
reference, input files, expected frames, timestamps, or native decoder.

The genuine MP4 is decoded as usual. The test independently measures maximum
absolute signed 16-bit sample value from those retained PCM bytes, binds it to
the production audio clock, and calls the exact existing waveform comparator.
Expected technical result: `mismatch / decoded_clipping`, with the real worker
recording `FINAL_WAVEFORM_HELD`, no completed Render or Verify artifact, no
successful private export receipt, and no public approved export. Source,
Timeline and Captions remain intact; provider calls and spending stay at zero.
No application/runtime behavior or tolerance is modified.

The native waveform measurement happens inside actual private **Render**,
after strict AAC decode and before a candidate is staged as a worker result.
The separate private **Verify** node checks the exact immutable proof and
rebound artifact rather than invoking a second waveform comparison. Clip
detection is therefore an upstream prerequisite for successful Verify, not a
second decoder at Verify time. The unchanged positive control is
`test_actual_narrated_mux_and_verify_reopen_exact_native_media` in
`tests/test_v3_private_narrated_handoff.py`, already part of
[development's earlier successful native CI](https://github.com/ReelFurnace/cutline-studio/actions/runs/50012002070).
This new adversarial fixture needs GitHub-hosted evidence before acceptance.

Signed PCM sample saturation is not an intersample true-peak measurement,
an assessment of intelligibility or loudness, or a creative verdict.
The fixture also does not prove weakly mismatched but nonzero narration
or arbitrary partial black/frozen footage classification.

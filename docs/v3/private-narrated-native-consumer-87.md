# #87 private narrated native consumer

The opt-in `private_narrated_native_handlers()` registry now consumes the
current narrated Render authority. It reopens the exact measured edit using
the same active run’s completed timeline, authenticated raw Flite take and
canonical VTT before entering the native mux. Exact fractional-frame silence diagnostics
are rederived from the pinned source sample counts and retained unchanged in
the active timeline identity; they are not rounding overrides. It does not use or fake the
historical completed-run origin. The handoff-only registry remains available
to stop before mux; the normal app and silent registry are not redirected.

One bounded mux attempt verifies the planned and strictly decoded PCM,
zero-origin AAC clock and audible-window waveform, visual cut markers,
dimensions and exact frame endpoint, and VTT bytes matching the already
completed Captions producer. It copies the exact verified MP4 to the genuine
worker spool. The Render stages its immutable proof against the original
claim and retained input attempts; the store checks original claim and bytes
before accepting Render output. Verify independently rebinds the original
timeline/raw/VTT producers and Render. The completed exact retained
`_verification` record, rather than a staged hash or an interrupted claim,
allows an owner-private success to reopen after restart. Active cancellation
still prevents completion. Normal/API Review, export, worker, and resume
remain unable to adopt private output.

Scope is fixed synthetic 15–60-second hard cuts, one original supported
pinned Flite take and complete cue evidence. Hosted tests include distinct
mid-speech cut markers and tampering with retained raw/VTT. No public or
paid/provider path, no arbitrary input profile, no listener/creative verdict,
and no >60-second narrated qualification. #87 acceptance still requires the
full adverse media matrix, ordinary app revision-specific hold explanation
and edit reapproval, plus the separate human/creative track. No completion
claim before actual hosted native checks and independent QA.

# #86 native hard-cut handoff (not wired)

Starting point: [the recipe](measured-hard-cut-argv-86.md) and the existing
offline worker. The added per-slot check compares **already collected**
observations. It neither runs a tool nor certifies a final export or quality.

## Boundary and order for a future opt-in handler

1. **Pin/authenticate.** Require a new versioned offline node request bound
   to account/workspace, run revision, saved measured-edit revision+digest,
   exact input identities and hard-cut recipe digest. Do not reinterpret
   historical manifests. Reopen via `reopen_measured_edit`, derive immutable
   scoped asset sizes, recompute from the admitted tighter envelope and
   compare exact digests. Caller JSON is not authority for argv, observations,
   workspace/file paths or caps. No provider dispatch is needed.
2. **Materialize.** Within `AssetStore.private_directory("work")`, create
   a new mode-0700 attempt subdirectory on the same filesystem. Extend/reuse
   the `measured_edit._read_verified` descriptor pattern: O_NOFOLLOW and
   O_NONBLOCK open, fstat regular file, verified exact size/hash, destination
   created exclusively in the private directory with only a recipe alias.
   Hand the *same* authenticated snapshot to probes, motion decoding and
   mix. Do not reopen the retained mutable source pathname. Verify scope
   before opening, enforce minimum free space and aggregate/stage limits
   through every write, and clean only the exact owned temp directory.
   This does not protect against a privileged concurrent scratch writer.
3. **Normalize and seal.** Preflight the actual binaries/options and scratch;
   use one bounded ToolRunner and process cancellation, no shell, remote
   formats or MOV references. Capture strict complete decode and native
   frame observation bound to the sealed clip's verified size and digest,
   stream layout, pixfmt, square samples, all integer presentation ticks
   and observed last-frame duration. Use the chosen native build's
   reliable per-frame duration field, or hold if unavailable. No derivation
   from nominal FPS, container duration or audio; `probe_video` alone
   doesn't establish origin or observed tail. Require clock 1/15360,
   first tick zero, integer tick 512*i and exclusive end 512*N. Mux must use
   the same sealed bytes, not a later unchecked alias. No still/motion
   classification is asserted here.
4. **Independent PCM.** Prepare exactly one same-attempt 16-bit, stereo
   48 kHz WAV from the same verified source snapshots. Factor a private
   snapshot consumer from the existing `audio.mix_audio` intent: it cannot
   currently take already-authenticated snapshots without re-opening its
   source store paths. Keep full native takes at absolute offsets, permit
   only bounded rounding and declared silence, and check exact WAV sample
   count and layout before mux. Keep exact verified VTT as a separate
   artifact. #83 owns wider audio policy and mix provenance.
5. **Commit and restart.** Strict media verification plus the #87 current
   export+VTT binding must gate public availability. Use
   `media_probe.publish_new` only within the worker's private destination,
   then the existing asset ingest and fenced claim completion; never
   expose provisional bytes to HTTP. Check cancellation through the tool
   and immediately before handoff. `V3Store.complete` validates the exact
   producer/claim but can preserve a late immutable output after cancel;
   `_finish` forbids that run from reaching review while cancelled.
   Crash after ingest or a lost acknowledgement should reopen the original
   producer artifact and revalidate current provenance, not redo upstream
   work by default. The worker's reuse branch can skip the render handler,
   so do not put the only freshness check there. Preserve prior approved
   revisions. Bind stable hashes/identities and bounded diagnostics, not
   temp paths or wall-clock values as reusable output identity.

## Hosted integration cases when a native adapter exists

- `test_normalization_truth_uses_same_source_snapshot_during_path_change`:
  authoritative path substitution has no effect on the locked snapshot;
  replaced intermediate/mux alias, cross-scope/digest substitutions,
  delayed native PTS, wrong layout or short decode hold before mux.
- `test_native_cut_adapter_uses_exact_normalized_clocks_and_one_mixed_pcm`:
  two/five clips with actual presentation timing, one absolute whole voice
  crossing cuts and declared silence, exact MP4/VTT hashes and worker
  read-path binding.
- `test_render_cancel_after_verify_and_restart_retains_verified_producer`:
  inject cancellation during normalize/mux and between verify/ingest/complete,
  then lose acknowledgement after ingest. Earlier reviewed bytes remain
  readable, no cancelled candidate becomes downloadable, and exact proof
  is checked on resume with no resubmission.

This slice does not duplicate #87's final-cut/transition marker checks or
change legacy limits. Dependencies, native CI and independent compatibility
review still gate real execution.

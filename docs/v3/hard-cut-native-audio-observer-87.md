# Private native AAC clock rehearsal (#87)

The #253 public synthetic rehearsal still performs its existing stages and
returns its original numeric summary. The new private sibling requests
only a real decoded AAC clock on top of that same #253 attempt, with no
argument to supply a file, fixture evidence, or arbitrary callback.

After #253's strict decode leaves a closed MP4 candidate and sealed raw
stereo s16le PCM in the owner's temporary directory, the internal collector:

1. Independently rehashes the candidate and checks the exact strict PCM seal.
2. Collects the selected audio stream and actual decoded frame PTS and
   nb_samples from ffprobe under the same ToolRunner, deadline, MOV edit-list
   behavior and stderr/stdout limits. Exact show_entries selects only the
   pinned stream and frame fields; broad display flags are not enabled.
   No PTS rewriting, synthesized timing, resampling, or PCM adjustment occurs.
3. Reads the exact bounded no-follow raw PCM and passes it alongside the
   observations to #255's private decoded-clock parser. It compares against
   the original strict decode's numerical count, not a guessed AAC count.
4. Rehashes candidate and raw PCM after observation. The outer attempt also
   rechecks inputs and completed speech bindings, then destroys its scratch.
   No same-UID attacker exclusion is claimed beyond the private owner model.

The returned clock is numeric/digest-only, and can report real gaps/offsets
or hold on incomplete observations. The native fixtures cover the
15-second minimum measured silence mux and real short AAC with a deliberately
shortened raw file that matches its own seal but not actual decoded extent.
There is no published/native final acceptance, clip marker/waveform/sidecar
claim, trusted receipt/ownership record, storage, worker, or provider change.

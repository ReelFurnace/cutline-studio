# #86 shared private normalization and next native mux

This context keeps verified normalized files live in one private attempt.
The single-slot rehearsal still returns only proof and cleans up. A complete
future mux must select **all** recipe ordinals in order; never render a subset.
This patch does not prepare audio, mux, write durable assets or connect a worker,
provider or route.

1. **Private video inputs.** Open one scoped synthetic attempt with the
   admitted edit and exact hard-cut recipe. `_open_normalized_attempt` retains
   one copy per selected original revision in owner-only scratch; aliases all
   come from the recipe. Strictly inspect each actual normalized MP4. Recheck
   sealed hashes immediately before and after reading those same bytes. This
   does not claim protection against an adversarial same-UID or privileged
   scratch writer.
2. **Exact speech origin and current plan.** The staged #83 helper prepares a
   take only from an authorized completed run. Its timeline/plan hashes belong
   to that run, not a new measured edit using the same phrase. Read canonical
   current `legacy_cut_projection`; compare verified absolute sample window,
   logical placement ID, full native sample range/rate/layout and exact
   revision/hash to the origin proof. Check native prep receipt and
   attenuation/resampling profile. A supplied hash/dataclass grants no
   authority. Recompute current mix plan and call `assemble_offline_fixture_pcm`
   with controlled prepared takes. Require assembled plan hash to match the
   current plan. An all-silent positive may have no takes; speech across cuts
   still needs a real verified take.
3. **One verified WAV.** Write one exclusive recipe alias containing complete
   zero-filled-where-declared 48 kHz stereo s16 PCM. Enforce
   `mix_output_limit_bytes` before/during write, header included. Seal WAV
   bytes and verify its exact sample count/profile, and independently bind
   raw PCM SHA/windows. A raw PCM SHA alone is not a WAV SHA. No trim, stretch,
   optional tracks, or zero-padding to conceal a shortfall.
4. **Mux and separate #87.** Inside that attempt, verify every exact retained
   slot and mixer WAVE; execute only reviewed mux argv and cap. Require strict
   complete final video/AAC decode, actual zero-start presentation time, exact
   cadence/observed end, exact planned duration and bounded decoded AAC
   tail and pinned narration waveform. Keep exact VTT sidecar binding.
   Existing `validate_export` cannot establish final boundary/content
   observations by aggregate motion sampling alone. #87 must still show exact
   first/last and cut-neighbor content/evidence and publication binding. Do not
   hand a provisional result to a durable store or user from this harness.
5. **Limits.** `ToolRunner` enforces child deadline, process termination on
   cancellation, per-file size, subprocess memory/CPU and bounded diagnostics.
   It is not a directory quota and does not cap Python assembly memory or
   preflight. This context accounts selected snapshots and normalized caps
   only. Before including mux, account for every simultaneously retained
   intermediate, WAV wrapper, candidate, verification PCM and overhead;
   enforce bounded exclusive writes and recheck actual free disk. The #83
   wrapper starts its own runner; share or clamp deadlines and check cancellation
   between native/CPU/IO blocks, not just after preparation returns.

Next hosted no-provider case: use one authorized completed source run with
real pinned speech/captions, then a separate measured edit whose two/five
visual cuts cross the same exact speech. Negative controls: nonmatching
speech origin despite equal bytes, same-size normalized/WAV substitution,
wrong PCM extent/hash, cancellation after decode. Keep older reviewed
output and original takes intact. When later wiring the worker, use
no-clobber private completion and producer attempt checks; verify freshness
on resume and before public reads. A late internal immutable artifact may
survive cancel or lost acknowledgement but is not public; see the
[native handoff](measured-hard-cut-native-86.md).

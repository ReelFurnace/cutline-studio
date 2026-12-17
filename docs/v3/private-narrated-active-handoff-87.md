# #87 narrated private Render input handoff

A separately isolated owner-only compiler, `offline-native-narrated-claim-caption-1`,
requires a local unbound raw speech node and actual Captions completion before
its Render can claim. No existing speech compiler, silent private graph, app
route, normal reader, speech authority or historical completed-run witness is
changed. Explicitly choose the narrated private Store mode rather than the
silent private mode. Each mode picks only its own compiler; ordinary workers
and Review do not adopt either.

At the live local Render claim, authenticate the exact immutable Timeline,
raw speech and VTT predecessors, independently produced under their own
original attempt and materialized request. Require the complete pinned
caption report and exact canonical Caption producer bytes, the sole original
Flite request and measured complete raw PCM, and the exact 48k sample mix
plan. Read each file through its bound size/hash and recheck byte pins and
the current claim before finishing the handoff. Caps: 24 MiB raw narration,
256 KiB frozen timeline, 64 KiB WebVTT; decoder validation reads bounded WAV
chunks. No original speech text or raw PCM is persisted or returned.

The handoff-only diagnostic registry still deliberately holds
`PRIVATE_NARRATION_HANDOFF_ONLY` without invoking native mux or creating an
MP4, Verify output or successful receipt. The separate
[private narrated native consumer](private-narrated-native-consumer-87.md)
uses this same typed authority for actual rendering. The hosted handoff
fixture uses a real local pinned Flite producer, actual Captions producer and
a cue crossing a planned visual cut; it alters either retained raw or VTT
bytes to confirm custody refusal.

The handoff alone does not qualify rendered media, satisfy the broader #87
artifact failure matrix, grant production/provider permissions or close #87.

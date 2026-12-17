# Private offline app render above 60 seconds (#84/#86)

In development, the private owner-only V3 Review workbench exposes a
61-second offline test render only when both V3 offline and
CUTLINE_V3_LONG_SILENT_RENDER are enabled and public/live execution is off.
The browser builds five synthetic cuts, previews through the ordinary V3
plans endpoint, and queues through the ordinary runs endpoint after separate
explicit confirmation. It displays the exact frame count and does not start
paid work, synthesize speech, or silently change the requested minimum.

The admitted profile accepts 1,801–1,830 total frames at 30 fps, an explicit
minimum in that range, no target or user maximum, five distinct hard-cut
sources and one fully silent track. The 1,830-frame bound is this profile's
resource limit, not a user duration maximum. Ordinary saved requests keep
their original compiler, duration rules, targets and sources. Narration,
caption cues, transitions, imports and provider references are rejected here.

The durable run has its own immutable compiler pin. Subscribers to the old
compiler cannot claim or recover it. In the current host, resume and claiming
require the matching private startup feature; if web and worker run in
separate processes, both must use the same reviewed software and flag. A
disabled worker preserves the queued or interrupted run and its saved source
revisions rather than playing it through the old timeline.

The ordinary worker saves generated moving local sources. The new timeline
checks measured source windows via #84 and keeps exact artifact pins. The
#267 strict native serial render is permitted to copy only its verified bytes
to the worker's original exclusive node slot. The independent verification
node reopens those exact bytes and checks the physical H.264 frame clock,
exclusive endpoint, matching stereo AAC clock and strict decoded silence.
It also observes two distinct native frame samples in every cut. That proves
the sampled movement, not all possible motion, creative continuity or
production acceptance. Standard Review opens the video and evidence only
after every node is complete; the VTT is a no-cues explanation for explicit
silence. No change to paid, public, production or staging controls.

Hosted coverage targets private browser authoring (no queue from preview),
server refusals, cancellation and compatible resume, worker restart retaining
the original clip, the 1,830-frame/61-second native output, silent program
2,928,000 samples, and the ordinary Review binding. Hosted checks, not a
capability flag or a completed preview, establish whether it works.


The rollback witness exercises the immediate development predecessor
`b1373c3b35cc86394f29aeb24694a5e98068545e` and the current feature-disabled
worker against an actual interrupted claim and HTTP Resume. Neither can
interpret or adopt the new work; the original run, nodes, attempts, events and
shared admission state stay unchanged. Only a compatible worker can retire
the claim. This is not a rollback qualification for older builds: the
archived `cf460ca` worker predates its recovery-time compiler check and must
not run against a workspace that contains these newer executions.

# #91 offline finding-to-repair handoff

The reviewer selects one independently pinned synthetic character, geography,
or prop fixture plan. `SyntheticContinuityRepairReview` checks the exact
fixture scope and calls the existing full-frame assessor itself; it never
accepts caller-supplied verdicts. Each demonstrated contradiction nominates
only its shot, with the requirement ID, exact source revision, byte hash,
decoded RGB hash, and half-open frame interval at the given frame rate.
Inconclusive evidence goes to manual review, not the repair set. A fully
passing shot stays unaffected; an unknown shot is not certified reusable.
A shot may have one confirmed failure and a separate unresolved dimension.

The read-only advice requires the current selection, binding and report pin
and revalidates the sealed asset rows and bytes. Choosing new footage, clearing
the selection, selecting the same footage again, or starting a new review
instance expires prior advice. Repair remains advisory: no Review mutation,
price/consent, edit, dispatch, or creative approval. This is the fixture-only
handoff for offline calibration, not an integration with ordinary/private
owner workbench assets, a continuity model for natural footage, or durable
history across a restart. Owner workbench #90/#93 retains its independent
authority, scope and live gates.

Hosted regression uses actual FFmpeg-coded MP4s to exercise all three
handoffs, narrow affected shot sets, explicit unknowns, reselected identical
plans, changed asset revisions, and changed bytes after assessment.

The character-fixture bounded planner consumer accepts the current advice pin with an exact
scoped stored offline execution and the corresponding prior continuity
binding. All execution video nodes must explicitly name the assessed footage
revisions; the same names and manifest alone are insufficient. The stored
entity context must also express the same coded identity, coat, and declared
inter-shot changes in the same chronological video order. Prop and geography remain advice-only here. A human-authored
text-only correction targets just the nominated shots. The real existing #90
planner prepares and saves its immutable impact report; the fixture consumer
revalidates that report's exact digest under the continuity and review locks,
refuses any proposed change outside those shots (including edits to timeline,
audio or broader dependencies, and changes to bible/approval/capability pins),
and returns preserved revision pins for the
unaffected footage. The consumer never changes a saved selection, enqueues a
job, admits execution, creates a quote, or writes to the ledger.

The hosted rehearsal parks a compiled stored origin with explicitly bound
fixture clips and checks real repair impact generation plus source/digest/ABA
refusals with unchanged store counters. It runs no worker/provider and makes
no normal-duration playback or real footage repair claim.

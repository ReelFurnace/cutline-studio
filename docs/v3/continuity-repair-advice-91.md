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

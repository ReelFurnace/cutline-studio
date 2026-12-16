# Offline review projection for continuity repair

The repair record's frame-source lineage is not proof of the earlier reviewed
export. Several runs can share the same manifest. Internal server code must
select the exact prior run, submitted review, complete binding digest and
export revision/hash independently of client input. For a later integration,
select those pins from an authoritative server relationship; do not guess
from filenames or take them from the client. This offline module does not
create that relationship or change any route or persisted current status.

The projection verifies the selected repair, reads the historical review
through the authenticated Review service, compares all exact pins, and
rechecks the repair. Historical evidence is not rewritten or re-approved.
An affected edit reports reassessment even if no shots need regeneration
(e.g. a duration policy changed). No detected continuity change still
confers no creative or technical acceptance. A stale or missing selection,
review, permission, or artifact fails closed. Existing history remains
separately readable under its existing scope rules.

This is read-only evidence, not an admission transaction or a live quality
verdict. #93 must independently bind any later executable quote and approval
to a currently verified repair; this projection cannot authorize spending,
dispatch, reserve, release, or settle anything.

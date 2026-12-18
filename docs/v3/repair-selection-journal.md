# Offline continuity-repair selection event contract (#90)

This pure module prepares typed immutable events and checks predecessor
binding. It does not load/store an active head, create a database object,
authenticate a user, look up assets, or call the offline review projection.
The application cannot select a repair review through this module today.
A prepared event is not a report of an active review or an authorization.

A future server writer must establish the authenticated account/workspace,
Review service principal, and stable server-owned edit ID independently.
Require an explicit select or clear; do not infer the latest run/session,
trust tab storage, reuse an idempotency nonce as authority, or use a
conditioning-frame source as the historical reviewed export. Selection
identifies the exact repair revision and set digest, proposed binding and
lineage revisions, plus the historical run, submitted session/decision,
binding/decision digests, and export revision/hash used by the projection.

Use a scoped, durable, append-only writer that atomically compares the
observed head's generation and digest before appending, persists the new
head on commit, and reloads it after restart. A clear is a tombstone and
never resets the head to generation zero. A stale retry, including the
same pins after selection changes away and back, holds; inspect the saved
head to recover a lost acknowledgement before proposing a new transition.
Only generation zero has no event digest. Absence of a verified persisted
head is not a reason to assume a fresh journal for a previously used edit.

At that boundary recheck exact persisted current edit/binding, current
rights, and immutable scoped review/export pins; use the existing scoped
SQLite writer and respect continuity's file-lock order. Do not call the
read-only projection as an admission check or reacquire a held lock.
Storage and concurrency/restart fault injection are follow-up work. The
pure fixtures cover versions, clear/reselect, competing proposals, scopes,
missing pins, and separate runs/sessions with equal export hashes.

No provider request, quote, reservation, conversion of a historical
approval to current approval, public route, or active product integration
is added. #93's quote and consent must use a future independently verified
exact active selection; they are not represented by an event here.

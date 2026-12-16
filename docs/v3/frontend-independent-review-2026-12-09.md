# Independent frontend foundation review — 9 December 2026

Reviewed author source: `a32425f202eb3a7dc3401e89987dbdb35b0027d2`, tree
`c73c3f003646b61fdbfc62903edb60d000ce2209`, based on the reviewed director
composition `77edfb8`. Scope is #147: the reproducible static frontend foundation
and minimal read-only consumer. Full inspector/write/browser qualification stays
in #148–#151. The author checkout and its recorded build evidence remain frozen.

## Finding and correction

**P2 — early response rejection did not release the unread download.** The read
client rejected unsupported content types and malformed/oversized declared body
lengths before `boundedJSON` acquired a reader. Authentication/scope rejection
also occurs earlier. The outer `finally` then cleared the read deadline without
aborting the fetch or cancelling its unread body. The UI correctly withheld the
data, but its response resource was not deterministically released.

Three independent stream regressions failed on the original source: the
underlying stream's cancellation callback was never called for unsupported type,
oversized declared body and malformed declared length. The correction retains
the response outside the `try`, aborts the request controller in `finally`, and
cancels any remaining response body. The existing bounded-reader cleanup and
scope/error semantics stay in place; there is no retry or additional request.
Five regressions now include authentication and mismatched-account rejection,
asserting stream cancellation, released reader ownership and an aborted request
signal. All 25 component/read tests and the strict typecheck passed after the
correction. A separate agent reviews this root-authored correction before merge;
root's review of the original author source is not self-approval of that fix.

## Independent account and integration evidence

An additional real Studio WSGI regression uses two authenticated public-account
identities with the same visible/default workspace name. It saves a source and
director job through the real scoped API in account A, verifies the inspector's
escaped account metadata, rejects A's pinned link under account B, and confirms
B's current shell and source-review API cannot reveal A's plan. Both accounts
retain zero runs and zero spending. This extends the owner's private-account
fixtures without substituting an invented successful plan response.

The new account regression, existing filesystem/route tests and unchanged
director UI suite passed **18 tests in 13.991 seconds**. The 25 component/read
tests include the original actual two/seven-shot saved responses, independent
narration/silence, text-only supplied sources, scope changes and lost-response
handling. Counts overlap with later full CI and must not be added together.

Source review checked the closed manifest schema and descriptor-relative bounded
reads, authentication and scope, CSP/private/HEAD behavior, separate DOM ownership,
GET-only React effects, build-only Node stage and preserved existing image/media
gates. No domain/policy-pin file or financial transaction semantics changed.
The built-asset inventory binds a tested output; a filename does not authenticate
arbitrary content from an attacker who controls the image.

## Remaining gates

Publish only a draft candidate until the correction's separate review and full
hosted CI pass. The source must build and pass the isolated Python-image checks;
native ARM64 remains mandatory for staging. Local component/WSGI checks do not
establish real-browser layout, keyboard, media or manual accessibility behavior.
No paid provider request, cloud change, user-volume operation, production command
change or deployment is part of this review.

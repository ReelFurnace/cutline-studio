# Durable private dissolve admission (#86)

The trusted caller must construct a `V3Store` with the explicit
`private_dissolve_worker=True` policy on the same standalone owner/default
offline scope already required by the private native receipt profiles.
It must have legacy-key support disabled and no account budget or fixture
dispatch authority. The option is mutually exclusive with the other
private/long-silent modes. There is no public/private HTTP mutation route,
new application setting, or automatic queue submission in this slice.

`compile_private_dissolve_execution` reopens the actual saved measured edit,
recomputes the already-qualified fixed recipe, and binds its hash together
with the exact measured-edit revision and two retained synthetic source
revisions; it does not create a run. The new immutable compiler
`offline-native-dissolve-claim-1` uses a distinct descriptor and graph
rather than adapting the edit to the hard-cut manifest. Its canonical
descriptor explicitly records [0,230) and [220,450), a ten-frame overlap
and exact 450-frame result. All nodes bind the edit and recipe digests.
For every new run, even if a trusted caller directly supplies a structurally
self-consistent execution envelope, the Store independently reopens the
actual saved edit and source revisions, recomputes the authoritative
recipe outside the transaction, and compares the entire canonical
execution. The admission transaction then rechecks immutable source rows by
exact opaque ID, kind, provenance, size and digest. No decoder or provider
work runs under that transaction.

The ordinary reader/worker and other private worker profiles cannot
interpret or adopt this new compiler. An ordinary list, status, export,
claim, recovery or resume does not disclose or execute it. Historical
envelopes and recipes are unchanged. There is no same-run resume for
an interrupted private claim; a compatible recovery worker holds it and
preserves its bound inputs. A new separately authorized execution would be
required. Neither arbitrary overlap, narration nor caption cues are enabled.

This candidate is deliberately an **admission and persistence** leaf:
the Worker can materialize the three already immutable inputs, and
completion refuses computed dissolve outputs until the native output
writer is installed. This cannot show a completed receipt or export in
Review. There is no supported handler for derived outputs yet. A manually
supplied trusted custom handler can materialize unlinked private bytes
before Store completion rejects them; such rows remain neither accepted nor
visible as an export. Hosted coverage exercises the exact source pins
through real Worker ticks, a fresh scoped Store after an interrupted claim,
absence of ordinary visibility, self-consistent forged recipe and source
ordering rejection, and no provider activity or budget.

The next leaf must make the actual same-claim native Render use the exact
compatible actor, copy only its already-validated candidate into the
exclusive node spool, bind the exact timeline/Captions producer and
immutable source/edit/recipe facts before staging, then reroute
completion and Verify through the existing private receipt fencing.
Only after successful immutable Verify can the existing owner-offline
Review gate be extended to the new private profile. No format migration,
new public gate, legacy/published output, provider revenue, or captioned
dissolve is inferred from this admission leaf.

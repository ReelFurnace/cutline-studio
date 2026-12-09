# Entity and reference planning contract

Scope: #89, within #51. This increment implements a scoped planning service and
offline adversarial tests. It does not enable image conditioning, submit a
provider request, reserve money, or establish that generated footage preserves
identity. #90 owns execution dependency/invalidation wiring; #91 owns visual
assessment of actual footage.

## What the service owns

`cutline/v3/continuity.py` uses existing immutable `AssetStore` JSON revisions.
There are no new database tables, queue states, execution routes, or public
upload/review endpoints. Each record is scoped by its `V3Store`, exact schema,
private service producer, provenance, content digest, and opaque asset revision.
Ordinary imported JSON cannot become an authoritative record by naming an entity
or claiming that rights were verified.

| Record | Persisted authority |
| --- | --- |
| Entity bible | Stable entity IDs/kinds; durable identity attributes; named state variants; required/optional references; authenticated reviewer principal and authorization revision; immutable parent revision/hash and version |
| Reference review | Exact bible and media revisions; measured PNG hash/type/dimensions; original provenance; depicted entities and reviewed state attributes; allowed mode; decision; retained human rights attestation and scoped evidence hashes; principal; previous review |
| Reference binding | Original draft and digest; final strict manifest/digest; exact capability and policy pins; selected media/approval revisions; per-shot identity/state context, permitted changes, and inclusion/omission explanations |

The current policy is `cutline.continuity.2`; its persisted asset guard and
explicit old-history upgrade are documented in
[`asset-history-upgrade-contract.md`](asset-history-upgrade-contract.md).
Policy-1 bindings are retained but must be explicitly rebound before reuse.

The application must create `ReviewPrincipal` from authenticated authorization
state, including its permission revision. It must never deserialize this object
from model output or request-provided role/verification fields. The service
rejects dictionaries and principals from another account/workspace. This is an
application trust boundary, not a cryptographic sandbox against arbitrary Python
code or a database administrator.

Human `owner_attested`, `license_attested`, and `consent_attested` decisions
record what an authorized reviewer attested and the exact evidence retained.
They do **not** establish legal ownership, prove that consent is sufficient, or
automatically confirm who appears in the image. The public review/upload workflow
and its authentication/authorization integration remain separate work.

## Identity and state stay separate

The bible's `identity` attributes are durable cues. Its named `states` describe
variables such as wardrobe, age, held object, prop holder, or lighting. State
attribute keys cannot overwrite identity keys. A revised bible creates a new
asset revision and preserves the previous version; existing plans keep their
original pin until deliberately rebound.

The existing strict draft schema supplies visible `entity_states`. In this
service, `start_state` and `end_state` name approved bible variants. Unknown
variants are held rather than inferred. Existing manifest semantics require a
reason for a change within a shot or between appearances. The binding also
records which attribute keys change in each case, so a declared age/costume
transition is distinguishable from an accidental mismatch.

A reference annotation identifies depicted entities, a reviewed variant, and
which state attributes the image actually provides evidence about. A portrait
can omit a held-object claim; an image of a cup in Alice's hands can explicitly
include both subjects and the holder state. Missing annotation is not invented
visual evidence. These annotations are reviewed human/service assertions, not
an automatic vision assessment.

## Selection and failure behavior

Model drafts enter with empty `assets` and `reference_asset_ids`. The model
declares entities and intended state; trusted service callers supply the pinned
review pool. The input draft receives full structural/semantic validation with
only the minimum reference count deferred until service selection. The final
manifest is validated against the original, exact capability bounds.

For each shot, candidates must depict only entities visible in that shot and
must match every reviewed state attribute they claim. References with additional
unrelated subjects, an old incompatible wardrobe/age/holder state, or an
unsupported usage are omitted with an explanation. A reference is never selected
because it belongs to the first shot or the immediately previous shot.

The selector deterministically prioritizes uncovered required entities, then
uncovered relevant entities, breaking ties by the pinned approval revision. It
stops after required coverage and the mode's minimum are satisfied, within the
mode's maximum. This bounded greedy policy is not a promise of optimal set
cover. If it cannot satisfy mandatory coverage, it holds with an actionable
reason; it never inserts an unrelated reference to satisfy a count.

Eligible media must still have the current approved review and intact media and
evidence bytes. Explicit expected-previous review checks and a nonblocking local
review lock prevent blind concurrent replacement. A withdrawal adds a revision
and remains possible when the media file has already disappeared. Historical
reviews and media are retained. A stale selected approval cannot be reused by
relabeling it or submitting the old asset ID.

The current review is the terminal record of one complete verified predecessor
chain. Physical row order and timestamps confer no authority. Forks, missing
parents, detached histories, cycles, and changed media identity are held. The
128-revision per-media limit reserves its final revision for withdrawal; the
service does not truncate evidence when capacity is reached.

Revalidation compares current included authority and the exact bound manifest.
Omission explanations remain historical evidence. An unrelated, unused image's
withdrawal does not invalidate a location-only text plan. Cross-tenant or missing
authoritative records still fail closed. None of these operations regenerate or
delete a paid asset.

## Media and provider boundary

The current [Omni documentation](https://aistudio.google.com/docs/omni), checked
9 December 2026, describes up to six reference images. First/last-frame input is
a separate operation with its own duration limits. That documentation establishes
a planning envelope, not this account's entitlement, tested transport support,
or actual continuity quality. The service consumes the application's pinned
capability profiles rather than capability claims inside model output.

This increment accepts static, noninterlaced, 8-bit RGB/RGBA PNG references only.
It verifies the signature, chunks/CRCs, bounded decompression, scanline layout,
dimensions, content digest, and recorded media measurements. The 8 MiB file,
4096-pixel dimension, and four-megapixel bounds are conservative **application
policy**, not claimed provider maxima. Evidence files are scoped JSON/images
within the same byte bound. PNG animation, unsupported formats, changed hashes,
missing files, and incompatible measurements are refused.

`prepare_provider_request` revalidates the saved binding and checks the trusted
provider scope/node/model/capability pins. For an unconditioned text shot it
delegates to the existing `prepare_omni_request`, preserving the prompt exactly.
It never concatenates a universal entity/reference prompt. For any conditioned
shot it raises `CONDITIONING_ADAPTER_UNIMPLEMENTED`; first/last-frame roles are
also held pending their separate qualified contract. The synthetic offline
renderer continues to reject conditioning.

The preparation helper creates no execution run and grants no dispatch
authority. Final execution admission must bind this reference evidence to the
actual graph revision, pricing/consent, original credentials, and dependency
records. That integration is intentionally not represented as complete here.

## Examples and criterion map

`tests/fixtures/v3_continuity/entity_bible.json` and
`tests/fixtures/v3_continuity/seven_shot_draft.json` provide readable inputs from
the exercised fixture builders. The draft's reference fields are intentionally
empty before service binding. Test media are tiny generated color PNGs, and
rights attestations are explicitly synthetic fixtures; they are not images of
Alice/Bob, proof of real rights, or continuity-quality evidence.

| #89 criterion or case | Evidence in `tests/test_v3_continuity.py` | Limit |
| --- | --- | --- |
| Stable IDs, immutable versions, separate identity/state | Bible ancestry, immutable asset row, exact-revision approval test | No public editing UI |
| Nonadjacent protagonist and alternating close-ups | Seven-shot fixture selects Alice/cup, then Bob alone, without copying unrelated frames | Selection metadata only |
| Prop handoff | Holder changes Alice → Bob; selected joint references follow the required holder | Actual action quality is #91 |
| Unrelated locations | Empty station/forest shots receive no character reference | Scene appearance not visually assessed |
| Intentional age/costume change | Elder/blue variant excludes adult/red reference; changed keys and reason retained | No generated footage reviewed |
| No fixed shot count | Two-, four-, and seven-shot reference binding cases | Bounds remain resource ceilings |
| Determinism and restart | Reordered review pool yields identical record digest; reopened service revalidates | Pins must remain available |
| Wrong tenant/model authority | Foreign principal/media/bible IDs, imported JSON, fabricated rights/asset fields refused | Server auth wiring remains external |
| Rights/deletion/integrity | Missing rights evidence, unverified review, missing/tampered media, withdrawal, supersession | Human attestation is not legal verification |
| Capability/type/resource policy | Reference count, no-reference mode, first/last hold, changed capability pin, PNG validation | Actual reference adapter remains disabled |
| No purchase or hidden execution | Text-only preparation and explicit conditioning hold; zero queue/spending mutations | #90/#91 and live gates remain open |

Do not close the parent continuity package from these data-model tests. Record
the independently reviewed commit and hosted CI before advancing this service
increment; public integration and actual conditioned-video evidence remain
unavailable until their own acceptance gates are satisfied.

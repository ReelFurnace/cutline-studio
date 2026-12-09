# Independent review: isolated restore rehearsal

Date: 9 December 2026, Asia/Kolkata. This is an independent agent review of
another author's implementation for
[#109](https://github.com/ReelFurnace/cutline-studio/issues/109). The reviewer did
not implement the rehearsal or its correction. Only disposable synthetic data
and the author's retained synthetic evidence were used.

## Decision and exact scope

The corrected implementation at
`772720cead15e8521d3025fb5bc6b301a8fe57bd` has no remaining blocking finding
within #109's **isolated rehearsal preparation** scope. The earlier implementation
`e7bf3dcfb27e1563717916a83f014b6a43b20459` and evidence publication
`f042e0fdacc0f9d55d42f23b17805ef63f91e586` required the checkpoint-binding
correction described below. The regenerated evidence publication is
`26913ddb3d54c89690940bd681eb183829abd0e5`; its corrected full regression and
exact-source report have been independently checked as recorded below.

This conclusion does not approve a production restore, image deployment,
installed helper, migration of actual user data, paid activation, production
RPO/RTO, continuous off-volume audit journal, backup retention service or key
escrow. Those are outside the preparation scope explicitly stated in the issue.
#76 retains its separate migration and compatibility acceptance.

## Resolved finding: completion-marker contents were ignored

Before the correction, `reconcile()` checked only whether `RESTORE_HOLD.json` and
`verified.json` were files. It did not read their schema, checkpoint, inventory
digest or held flags. An ordinary temporary-fixture test restored a valid
snapshot, changed only `verified.json.snapshot` to another digest, then supplied
the original independently retained tail/checkpoint. Reconciliation still
succeeded and wrote `reconciled.json` claiming the original checkpoint. A
truncated marker and a marker linked to another copy also passed that presence
check.

This was a P2 recovery-evidence correctness issue. The observed path did not
activate paid dispatch; the finding concerned a false claim that the chosen
restore target was verified against the supplied checkpoint.

The correction retains `snapshot-manifest.json` during successful restore.
Before any restored application constructor or receipt mutation, bounded
no-follow reads now verify the manifest's semantic digest against the externally
retained checkpoint and its exact supported contract. Both completion markers
must have exact fields, supported schema, the expected checkpoint and actual
JSON boolean held values. The verified marker's initial inventory digest must
match the bound manifest.

The initial inventory is correctly kept separate from the current post-replay
inventory. A legitimate interruption between receipt and ledger commits may
advance current rows; the fix preserves the separately validated idempotent
replay transitions instead of incorrectly requiring those rows still match the
pre-replay snapshot. A prior restore without the retained manifest holds; the
code does not invent or automatically repair its verification evidence.

## Independent checks

Seven added tests in `tests/test_v3_restore_review.py` pass on the corrected
source: **7 tests in 9.415 seconds**. The command was:

```sh
PYTHONPATH=tests python -m unittest test_v3_restore_review -v
```

The local environment additionally supplied the installed repository dependency
directory. Tests use the existing real temporary-store fixture, with sockets
denied. The checks cover:

- Each completion marker bound to the expected checkpoint before constructors
  or receipt writes, with unchanged database inventory on refusal.
- Unsupported marker schema, false held state, an asserted dispatch grant,
  truncated JSON and a symlinked marker, all refused before opening the restored
  application.
- A new suggestion-spending obligation in the member account after backup,
  detected by the complete catalog-wide census before owner receipt replay.
- An uncatalogued SQLite database, held without initializing or altering it.
- An original V3 read deadline preserved through restore and reconciliation.
  Polling after that deadline makes no GET, keeps its original receipt and
  single dispatch, and does not release either accepted or uncertain exposure.

The source review additionally traced the real catalog enumeration, schema and
foreign-key checks, bounded no-follow regular-file copying, snapshot fences,
manifest-last completion, original credential references, provider journal and
ledger replay, conservative uncertainty, and the unchanged deployment epoch
checks. The supported tail replay acknowledges only the exact two pre-reserved
fixture attempts. A new, missing, changed or unverified liability holds recovery;
the tool has no path that assumes a lost interval was empty.

## Actual retained-media verification

The reviewer checked the original author's report SHA-256, all seven listed
retained-file hashes, all **224** recorded source component hashes against the
exact committed blobs, the source tree identity, snapshot manifest and tail
digests, external control values, and the final restored inventory. The observed
backup contained **3 catalogued databases and 52 payload files**; the resulting
inventory contained **40 artifact records**. The copied and restored logical
inventory identities matched the report.

Using the corrected code, the reviewer independently restored that already
generated actual-media snapshot into a new temporary directory. Reconciliation
ran twice; the second result and complete current inventory were unchanged.
The actual export verifier decoded both the legacy and V3 exports and matched
their immutable hashes:

| Export | SHA-256 |
| --- | --- |
| V3 synthetic export | `9fc199ef03968de9c62a5d1ad0e5c8dd219d28e965da147ca137c527b3d294a8` |
| Legacy synthetic export | `113857e1fc11b77b42af2906f53ed6a7633ab5152ab50262e0b7b45067e6a251` |

The independent restore/reconcile/decode took **3.726 seconds**, with zero socket
calls and zero new provider submissions. This was a check of the retained
snapshot with the corrected reader, not a new complete fixture generation or a
production RTO measurement. The original author's **3.772-second** measured
recovery phase likewise applied only to its controlled fixture; the report
explicitly kept production objectives and creative acceptance unverified.

## Supplied evidence and closure judgment

The implementation author's original **98-test** gate passed in **49.953
seconds** at `e7bf3dc`. Its coverage includes actual media generation/decoding,
all receipt replay interruption boundaries, the receipt-before-ledger gap,
unknown/new exposure, pins, incomplete/corrupt copies, disk-failure exceptions,
busy writers, retained epochs, compatible roll-forward, asset migration
rollback and interrupted deployment tests. That supplied result is distinct
from the seven tests and retained-snapshot exercise independently run here.

After the corrected source and final exact-source evidence are published and
merged through the required gate, the isolated preparation criteria of #109
are supportable for closure: reproducible execution on a real three-database
fixture; recorded boundary, integrity and timing; safe current-reader
roll-forward with original receipts and conservative exposure; an explicit
incompatible-image hold; and documented authorization points for later real
operations. The presence of synthetic provider responses is disclosed throughout
and does not become a claim of production-provider recovery.

No existing service, user volume, host configuration, registry or provider was
modified or contacted during this review. No previous forensic reproduction
script was run.

### Final corrected-source evidence

The corrected author gate passes **100 tests in 51.022 seconds** at `772720c`.
The reviewer checked its recorded log hash against the actual retained log.
The clean-source CLI also completed on that exact revision: **3.960 seconds**
for its defined fixture recovery phase and **35.864 seconds** total. Its report
still records three databases, 52 payload files, zero new provider submissions,
zero socket attempts and `production_qualified: false`.

The reviewer independently checked all **225** committed source component hashes
and tree identity, the new report, snapshot payload/logical inventory, retained
tail, both bound markers plus retained snapshot manifest, final inventory and
external control values. All nine retained-file hashes in the final summary
match the actual files. The evidence-only publication does not change the
reviewed implementation.

| Bound evidence | Exact value |
| --- | --- |
| Corrected implementation | `772720cead15e8521d3025fb5bc6b301a8fe57bd` |
| Corrected source tree | `41e64fc91b30e5c3f65db117b62c7bc3ef138560` |
| Final evidence publication | `26913ddb3d54c89690940bd681eb183829abd0e5` |
| Actual report SHA-256 | `0ae9ec3588149f9fa588af8ff81e6c5296f34c19632ddeace108bca45ecf5b63` |
| Snapshot semantic SHA-256 | `743b326619bb9a03fa9fdd23fd963c807858db2b86e4f5a760c579ccf0a64587` |
| Verified initial inventory SHA-256 | `37b62d3582cd71a16050899d9c4358cef42511301f849a730c7057d5967fd025` |
| Retained tail semantic SHA-256 | `395f1c2ce5ea7900443a9f0e66cb7f157125155b71b07250dcb784668be36194` |
| Final inventory SHA-256 | `c8625b891893dd599078b65ce1a95acd446f30b6949489f778dc05397f929591` |

These observations resolve the identified P2 and complete the independent review
for the scoped preparation result. They do not remove the remaining production
and #76 boundaries stated above.

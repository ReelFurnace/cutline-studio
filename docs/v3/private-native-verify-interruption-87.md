# Private narrated Verify interruption (#87)

Hosted test `test_actual_verify_interrupted_during_edit_validation_never_releases_a_receipt`
uses the same real two-clip, Flite, caption, and native Render fixture as the positive
narrated test. The first Verify tick obtains and persists a genuine local claim.
The private validator checks its retained predecessors and reads the exact bounded
measured-edit bytes. A test-only process-interruption sentinel then unwinds the worker
before its proof can be staged. The sentinel is not a normal handled media error,
and does not change or substitute input bytes, a validator result, or a receipt.

The claim is still running until recovery. A normal worker cannot adopt it. The
private worker on a fresh Store marks the exact original attempt interrupted, parks
the run as `PRIVATE_NATIVE_INTERRUPTED`, and refuses resume or late writes from
the retired claim. Recovering the same interrupted execution is deliberately
not a successful Verify: a fresh private execution is needed. The original
source revisions and the actual voice, timeline, MP4, VTT, measured edit and
Render evidence remain byte-authenticated and unchanged. The test requires zero
new Verify attempts, no Verify asset or receipt, no public export and no provider
or budget activity. The existing uninterrupted positive test still verifies and
reopens the exact narrated output, privately.

This models loss of a worker during Verify, not OS crash durability or interruption
in FFmpeg during Render. It adds no runtime, UI, paid or publication behavior.

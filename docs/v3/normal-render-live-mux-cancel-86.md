# #86: real mux cancellation in the normal private offline flow

The hosted normal-app 1,817-frame fixture first completes real Render and Verify, opens its owner Review, and saves the exact MP4, captions, and verification identities. A second, independently planned five-shot offline program starts through the same app and reaches the real native FFmpeg serial mux. The test suspends that newly started process group only to pin the timing window and then sends the ordinary owner Cancel action. Production cancellation must stop and reap the process, close its pipes, clean worker scratch, and leave no Render result or export for the cancelled run.

After restart, the earlier technically verified MP4, VTT, and verification record still have their original bytes and owner download identities. The earlier immutable Review binding still reopens. The owner can Resume the cancelled run; the normal worker uses the same five source attempts and exact saved timeline, and completes a new real Render and Verify without replacing inputs or issuing a provider call. No spend or transport receipt is created.

This is deterministic cancellation during an actual FFmpeg subprocess, not simulated success or fabricated human approval. It does not prove process timeouts, unsupported/corrupt source failures, external footage coverage, creative acceptance, or overall #86 closure.

# Native Render failure and prior-output retention (#86)

This is hosted-only coverage of the existing fixed private Render and Verify
workers, not a change to application/runtime behavior. It adds no public
render mode, new provider work, paid fallback, or deployment claim.

Two immutable synthetic moving clips form an uneven 224/226-frame cut on
the real 30 fps timeline, with an explicit silent program. A first Worker
run completes Render, Verify and an immutable owner-private receipt. The
test records the prior exact MP4, VTT, timeline and verification bytes.

| Case | Fault at the actual Render boundary | Expected |
|---|---|---|
| Disk | Override only the measured free bytes after normalized slots and the mix exist; call the real disk guard | `MEDIA_DISK_SPACE`; candidate child not started |
| Timeout | Rate-limit only the test final mux input and pass a 0.5 s timeout to the real ToolRunner | `MEDIA_TIMEOUT`; actual final-mux child killed and reaped |
| Cancel | Rate-limit the same input; commit real run cancellation immediately after the final FFmpeg Popen succeeds | `MEDIA_CANCELLED`; actual final-mux child killed and reaped, run cancelled |

No fault has a completed Render asset, staged Render receipt, Verify
attempt, success receipt or public export. Exact source revisions and the
old receipt, timeline, verification and served-media source bytes survive.
The test also checks no abandoned owned scratch/node directory and no spend
or synthetic dispatch. It checks the existing private policy denying
same-run resume after these failures. A separately admitted new private
execution finishes Verify from the same retained source pins. This is not
an automatic retry or a guarantee of recovery after an OS or volume crash.

This covers the actual native Render failure boundary, complementing the
earlier generic ToolRunner/disk cases and the separate Verify interruption
fixture. Crossfades, new supported media profiles, paid acquisition, actual
account behavior, release/deployment and creative acceptance remain separate.

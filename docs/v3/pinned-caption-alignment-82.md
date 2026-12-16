# Pinned caption editor recovery (#82)

The protected review page displays numeric current-run speech timing holds as a
separate, typed read-only status. It shows the planned and required frame counts
and the measured shortfall or unexplained quiet. Cancelling or resuming clears
the current typed status; generic history is not replaced with source details.
Bound review sessions distinguish measured utterance windows from spoken-word
verification. Partial or unavailable measurements are not a caption pass.

Explicit correction can use the existing scoped timing endpoints: read
`GET /api/v3/runs/{run}/timing-inputs`, save named visual and intentional-silence
decisions using `POST /api/v3/runs/{run}/timing-plans`, then separately consent
to start an offline child with `POST /api/v3/timing-plans/{proposal}/admit`.
The pinned caption compiler remains selected for a pinned parent. The editor
retains the original PCM revision, computes whole-utterance windows, verifies
sources again, and creates fresh derived timeline/caption records. Invalid
decisions remain held. These routes do not repair pronunciation, infer
word-level alignment, regenerate narration, or automatically edit the timeline.
The old Director lineage and default compiler are unchanged.

The ordinary hosted suite covers the scoped WSGI/DOM hold and explicit
retained-source correction. Existing hosted media evidence covers the rendered
caption proof. The hosted saved-reader Chrome harness includes the synthesized
hold at 320 and 390 CSS pixels with no HTTP writes. Other viewports, actual
assistive technology and human verbatim transcript quality remain separate.

The Studio projection is additive; the audited historical API remains
byte-identical. The native predecessor test resolves its original timing
service source from a retained snapshot with its original SHA-256 and original
inventory unchanged. The active timing service is evaluated separately through
the scoped WSGI edit test, using a same-run decoded H.264 calibration shot.

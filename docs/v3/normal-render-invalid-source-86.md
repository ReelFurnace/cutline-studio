# #86: reject missing and header-only retained sources

The hosted normal-app case admits a five-shot 1,801-frame plan, completes real native source generation, and saves the actual measured timeline. Without altering any saved asset digest, producer, or timeline, the test temporarily removes one verified source, then separately replaces it with just its authentic MP4 `ftyp` box. The truncated file has the original valid container header but no media body; it must not be mistaken for a valid retained source.

For both faults, the real Render claim stops before invoking FFmpeg/FFprobe, retains no new output or receipt, and exposes no download. The exact original bytes are restored after each attempt. A restart preserves all five original local producer attempts, timeline pins, and failed Render identity. Normal owner Resume queues the same run without replacing source or reporting an export. This focused fixture stops at successful requeue, avoiding another full 60-second Render/Verify; those successful same-input recovery paths are covered by #301 and #305.

This is fail-closed input custody, not proof that unsupported codecs are accepted and handled, or that FFmpeg decodes a malformed source. The supported ordinary profile does not accept arbitrary imported sources. No provider request, spend, runtime behavior change, or deployment.

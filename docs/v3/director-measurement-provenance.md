# Director measurement provenance

Issue: [#73](https://github.com/ReelFurnace/cutline-studio/issues/73).
This correction enforces the director's existing prohibition on inventing audio
measurements. It does not complete the broader creative or provider acceptance.

## Corrected boundary

At development `da5daf2e9cab59117173eeb7daf9e979367faca8`, a supplied director
response could claim `measured_duration_frames=720` for narration planned at 600
frames. The shared manifest validator used the claimed measurement for a
720-frame placement, so the draft was accepted. Keeping the same measurement
null correctly rejected the placement with `ILLEGAL_TRIM`.

Prompt policy `cutline.director.v3.2` now requires
`measured_duration_frames=null` for every audio segment, including intentional
silence. The director-specific response schema and semantic assessment enforce
that boundary. A supplied non-null value returns `UNTRUSTED_AUDIO_MEASUREMENT`
with the exact audio field path. The original response and digest remain in the
bounded attempt evidence; no value is silently rewritten to make a plan pass.

The response envelope remains `cutline.director.response.v1`: its field names
and structure are unchanged. The stricter prompt/schema policy has a new prompt
version and request digest. A label such as `recorded_provider_response` is
provenance, not measurement authority.

The shared manifest schema continues to represent measurements supplied by
trusted later media stages. This change only narrows new director responses.
Successful drafts still require execution compilation, complete pricing and
actual-media review; they never authorize provider dispatch. Correction counts
and uncertain-callback handling are unchanged. The default makes one supplied
callback; further corrections require the existing explicit bounds.

## Original evidence and compatibility

The original twelve-brief corpus remains byte-for-byte unchanged, including its
v3.1 prompt digests. Tests verify those digests with the exact archived director
policy, then separately exercise the same candidate plans under v3.2. They do
not relabel the original corpus as output from the new prompt. The paired
archived compiler supports tests of saved journal evidence when later compiler
policies change as well.

Director journals already pin the prompt version and implementation bytes.
Unfinished work under another policy remains held; this correction does not
migrate, replay or rewrite it automatically. Historical accepted evidence and
exact request replay must retain their existing read-only behavior. Compatibility
tests use the real archived policy rather than a fabricated version label.

## Verification scope

The focused regression covers the demonstrated bypass, narration and silence,
malformed measurement values, every accepted provenance label, retained raw
evidence, explicit correction limits, unchanged trusted manifest measurements,
and malformed audio shapes. Network access is denied in these tests. The
twelve supplied plans remain structurally valid under the new policy.

These are offline contract checks. They do not establish live model adherence,
provider schema support, measured speech quality, creative quality or production
readiness.

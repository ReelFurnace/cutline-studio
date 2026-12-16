# #73: one prism text-planning request, offline only

**Decision: no live request.** This is a new, reproducible projection on
`cb381618b5cbd9a4b618750c72e92294c885a99f`. It is not an earlier worksheet or
[#205](https://github.com/ReelFurnace/cutline-studio/pull/205)'s synthetic
custody envelope. There is no send function, provider credential, token-count
request, spending authorization, retry, media call or change to the product.

## Reproduce

From the repo root:

```sh
PYTHONPATH=. python3 -B -m tools.v3_prism_projection
PYTHONPATH=.:tests python3 -B -m unittest -v test_v3_prism_projection
```

Use the original [two-source prism brief](../../tests/fixtures/v3_director/prism-claims-v1.json)
and unchanged offline capability profile. One callback, zero corrections.
The test compares every field of the model request against the authenticated
WSGI journal's saved intent. The input includes the supplied source summaries, not a saved plan,
review decision or prior response. `fixture-video` is a synthetic target for the
planner, not an entitlement or a production video price.

The [pin](../../tests/fixtures/v3_director/prism-interactions-projection-v2.json)
records method, destination, public headers, model, byte count and digests.
`38bd7f37…` is the local Director prompt digest. The **17,676 UTF-8 bytes** of
the proposed JSON POST body alone (sorted keys, compact separators, no newline)
hash to `481909f1014f99777453314738b09f0a4a9bf3589856a0f4ff2e0395f3839b4a`.
The latter is not a digest of HTTP headers or a captured network transmission.
The existing transport's offline request-shape checks pass; its 65,536-byte
body limit and nesting limit do not prove acceptance by Google.

## Contract and failure controls

- [Interactions create](https://aistudio.google.com/api-reference/interactions-api/create-interaction):
  revision 2026-05-20, Standard Gemini 3.8 Flash, text only, foreground,
  non-streaming, `store=false`, no tools or prior interaction. This is not the
  older `generateContent` path or the Omni video adapter.
- [Structured JSON](https://aistudio.google.com/docs/structured-output#json-schema-support):
  retain the full local contract in the system text. Project only the documented
  constrained-decoding subset into `response_format`; use a singleton string
  enum for the version. In the v2 provider projection, omit numeric ranges and
  item-count bounds in accordance with [Google's complex-schema guidance](https://aistudio.google.com/docs/structured-output#simplifying-complex-schemas).
  The original prompt, local schema and Director validation still enforce
  those bounds, lengths, patterns and uniqueness. New schema keywords stop
  projection. The simpler request has not been verified with the provider.
  It does not reuse the v1 body pin, signing decision or prior reservation.
- The response example is **hand-authored**. Its ID and counters are synthetic,
  not claims about actual receipt syntax, tokenization or invoice amounts.
  Accept only that narrow fixture shape. Unknown fields, a different receipt,
  extra output, nonstandard tier, inconsistent totals, cache/tool usage or
  incomplete status require review. Invalid candidate text goes through
  Director validation exactly once. The inner limit remains 262,144 bytes.
- **Not a live response parser.** [Google's thinking guide](https://aistudio.google.com/docs/thinking)
  documents a signed `thought` step with an absent or empty summary even when
  `thinking_summaries: "none"`. This fixture deliberately rejects that shape
  before candidate validation, without printing the signature or response.
  The separate comparison below does not change that rejection baseline.
  A live adapter must account for such steps and their billed usage separately;
  a rejected envelope does not authorize a retry or establish zero spend.
- The reversed violet/red narration is structurally valid and still requires
  source review, just like the control. No automation verifies the actual
  science, storytelling or creative quality.

## Private transport compatibility (offline verification)

The private S1 sender ignores validated `Vary` field lines: this response is
not cached, and [RFC 9110 §§5.2–5.3 and 12.5.5](https://www.rfc-editor.org/rfc/rfc9110.html#section-12.5.5)
allow the comma-list value across multiple lines. Duplicate rules for all
other fields, framing, response size, media type, and deadline checks are not
relaxed. On failure after observing the network path, a private record contains
only an observed numeric status (or null), fixed category and an allowlisted
local transport code (or null). A held HTTP 200 is not proof of a valid or
settled plan. Mock encrypted quarantine can be assessed by the existing strict
synthetic fixture; that is not a new live-receipt parser.

## Private offline trace and authenticated replay

The owner-only sender appends a mode-0600 JSONL trace for the authenticated
attempt, at most one 256-byte line per fixed phase. It records local elapsed
milliseconds, numeric status, bounded response bytes, fixed transport code
or held disposition, never approval bytes, request or provider IDs, headers,
outputs, prompts, or credentials. Transport validation is not plan validation.
The trace is best effort and never authorizes dispatch, replaces a receipt,
unholds a reservation or triggers a retry. Post-open diagnostic writes wait
until quarantine and ledger handling return. A process stop may omit later
records or leave a partial line; absence does not prove anything about send
or billing.

When the signed attempt has a complete authenticated encrypted HTTP 200
receipt, run the reader from its exact installed runtime, even after the
offer expires, in a network namespace without external routes:

```sh
unshare -Urn env -i /path/to/venv/bin/python -I -B -S runtime/operators/prism_owner_replay.py
```

The reader verifies the original signed binding and decrypts only in memory.
It returns redacted local validation evidence with zero provider calls, never
exports plaintext or changes the receipt, journal, billing or reservation.
If the complete receipt didn't survive, there is no exact response replay.
Replay is not a new approval or a decision to release a hold.

## Signed-step comparison (separate, synthetic only)

```sh
PYTHONPATH=. python3 -B -m tools.v3_prism_signed_fixture
PYTHONPATH=.:tests python3 -B -m unittest -v test_v3_prism_signed_fixture test_v3_prism_projection
```

The [Interactions reference](https://aistudio.google.com/api-reference/interactions-api/create-interaction)
defines the signature as a string. The [thinking guide](https://aistudio.google.com/docs/thinking)
distinguishes a missing or empty summary from a missing signature. For this
single-turn experiment only, require exactly one signed `thought` (summary
omitted or `[]`), then one final `model_output` with one text part. The signature
is an opaque **synthetic marker**. Non-space printable ASCII up to 16,384 bytes
and positive explicit thought usage are local fixture restrictions, not claims
about Google's encoding, token counts or maximum signature size. Do not use
this comparison for history or continuation: stateless follow-ups would need
the original signed steps.

Decode the entire envelope once under the original 524,288-byte limit. Reuse
the fixed fixture identity, completed status and usage checks unchanged,
including the combined 8,192-token cap. Only the final text goes through
Director validation, once. The summary reports synthetic counters, text and
request hashes and review status; it does not retain the marker or raw output.
Unknown fields, tools, state, incomplete or ambiguous results stop the check
before a candidate is evaluated. A held or rejected example proves neither
an actual charge nor that retrying is safe. No actual receipt, service
compatibility, invoice bound, source correctness or release is qualified here.

## One-request readiness

[Published Standard prices and limits](https://aistudio.google.com/docs/models/gemini-3.8-flash#pricing)
checked 13 December 2026. For a **hypothetical uncached, no-tools** text request,
use the full 1,048,576 input limit and [8,192 combined output and thinking
tokens](https://aistudio.google.com/docs/thinking#token-limits). At USD
0.75/3.75 per million that is USD 0.817152 through 31 December; at 1.50/7.50
it is USD 1.634304 from 1 January 2027. The [token guide](https://aistudio.google.com/docs/tokens)
does not turn a byte length into a billable count. These are conditional
token-only bounds, **not invoice ceilings**. Account pricing, cutoff, charge
increments, currencies, taxes, applicable ancillary fees and full billed-input
coverage must be established before authorizing a purchase. Requote on drift.

Before a separately approved smoke:

1. Complete the S1 offline review and record remaining holds (#74 human
   calibration; #77 actual tariff and atomic consent; #78 evidence-based
   settlement and audit; #79 suggestion integration with that ledger).
2. Review an isolated, immutable test candidate with disposable data, isolated
   Settings/BYOK scope and no production worker, media or publishing access.
   Do not pass generated results through the offline-import journal as live
   evidence. That route intentionally returns `409 DIRECTOR_LIVE_DISABLED`
   for `mode=live`.
3. Tie account, workspace, project, credential version, exact method, URL,
   public headers, body digest, tariff expiry and invoice ceiling to one
   approved intent. Reserve atomically before dispatch. No retries, corrections,
   redirects or automatic fallback. Preserve receipt, redacted usage and
   attempt identity. A missing response or incomplete output may be billable:
   hold exposure until reconciled; never infer zero charge from an error.
4. Only after that evidence and separate exact approval, evaluate a single
   text response against the local validator and the supplied sources.
   Even a success would not qualify video generation or close creative review.

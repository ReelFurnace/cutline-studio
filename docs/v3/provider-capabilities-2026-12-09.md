# Provider evidence for the adaptive video pipeline

**Issue:** [#63 — T01.b](https://github.com/ReelFurnace/cutline-studio/issues/63)

**Retrieved:** 9 December 2026, Asia/Calcutta

**Status:** public documentation verified; account evidence and paid validation outstanding. This document is research, not a runtime configuration, release approval, or authorization to spend.

The configured Google models are documented. The fixed four-beat structure is an application contract, not a requirement of those models. The refactor can therefore introduce independent scenes, shots and speech passages without selecting another provider first. Public documentation alone does not prove that this installation's project, billing account, region or credentials can execute the proposed requests.

The companion [machine-readable evidence](provider-capabilities-2026-12-09.json) separates documented facts, application observations and unresolved questions. Its digest covers the canonical evidence JSON, not the contents of remote websites. Nothing imports it into production dispatch.

## 1. What the repository currently implements

Inventory baseline: upstream main [`7d4911ee335c86933289ed2e15ee16c059f35253`](https://github.com/ReelFurnace/cutline-studio/tree/7d4911ee335c86933289ed2e15ee16c059f35253).

| Role | Configured identifier | Implemented endpoint | Application assumptions |
| --- | --- | --- | --- |
| Script | `gemini-3.8-flash` | `POST /v1beta/models/{model}:generateContent` | Exactly four beats; JSON schema; 10,240 maximum output tokens; low thinking; 10-cent reservation |
| Speech | `gemini-3.8-flash-tts` | `POST /v1beta/interactions` | One voice passage per beat; 24 kHz WAV; 2–14 measured seconds per passage; 10-cent reservation |
| Motion | `gemini-omni-1.2-flash` | `POST /v1beta/interactions` | 720p portrait, whole-second duration, background execution, stored receipt; 8 cents per requested second |
| References | Same motion model | Image items within the motion request | Pilot requires exactly two saved JPEGs: subject and previous state |
| Reference generation / critic | No separate configured adapter | None verified in this inventory | No claim of an implemented, priced reference generator or critic |

Evidence: [`provider_settings.py`](https://github.com/ReelFurnace/cutline-studio/blob/7d4911ee335c86933289ed2e15ee16c059f35253/cutline/provider_settings.py), [`providers.py`](https://github.com/ReelFurnace/cutline-studio/blob/7d4911ee335c86933289ed2e15ee16c059f35253/cutline/providers.py), and [`google-and-settings.md`](https://github.com/ReelFurnace/cutline-studio/blob/7d4911ee335c86933289ed2e15ee16c059f35253/docs/google-and-settings.md). The JSON includes hashes of the locally inventoried files. A source-code constant is evidence of current application behavior, not a provider invoice or account entitlement.

## 2. Documented model baseline

| Model | Documented contract | Limits relevant to implementation | Primary evidence |
| --- | --- | --- | --- |
| `gemini-3.8-flash` | Text output; structured output; text/image/video/audio/PDF inputs | 1,048,576 input tokens; 65,536 output tokens; low/medium/high thinking. Minimal thinking is unsupported. | [Model card](https://aistudio.google.com/docs/models/gemini-3.8-flash) |
| `gemini-3.8-flash-tts` | Speech through Interactions; style annotations and prebuilt voices | 8,192 input tokens; 16,384 output tokens. Current speech features require `v1beta`. | [Model card](https://aistudio.google.com/docs/models/gemini-3.8-flash-tts) |
| `gemini-omni-1.2-flash` | Text/image/video input; generated video with native audio | 24 fps; 360p/720p/1080p/4K. 1080p and 4K are upscaled. | [Model card](https://aistudio.google.com/docs/models/gemini-omni-flash) |

The [video overview](https://aistudio.google.com/docs/video) identifies Omni as the current clip-generation API and records the shutdown of Veo 3.1 preview endpoints on 22 October 2026. Do not introduce an unverified Veo fallback. The [Omni model card](https://aistudio.google.com/docs/models/gemini-omni-flash) records routing from 1.1 to 1.2 on 3 December 2026. A stable model name does not establish immutable model weights or deterministic output.

### Motion modes and request validation

The following compact matrix describes public support, not an enabled application profile. Source: [Omni generation, duration and limitations](https://aistudio.google.com/docs/omni).

| Mode / parameter | Documented boundary |
| --- | --- |
| New video | Whole seconds 3–15; default 10; explicit duration overrides prompt |
| Aspect | `9:16` or `16:9` |
| Subject references | Up to 6 images; up to 3 per character, up to 2 characters |
| First + last interpolation | 3–10 seconds |
| Reference videos | Output 3–10s: up to three ≤3s inputs; output 11–15s: one ≤3s input |
| Edit | Input video ≤15s |
| Extend | Append 3–10s per turn; total ≤30s; last 10s context |
| Unavailable | Audio-reference upload, voice editing, prepending/middle extension, provisioned throughput |
| Generation controls | No system instruction, temperature, top-p, stop sequence or separate negative-prompt parameter |

Reference video audio is ignored; reference videos apply to new generation, not edit/extend. Region restrictions apply to uploaded-video edit/extend. Seed support is **unknown**: the generic [Interactions schema](https://aistudio.google.com/api-reference/interactions-api/create-interaction) contains a seed, but that does not establish Omni support. Store explicit reference roles; two images do not automatically mean interpolation.

**Implementation decision proposed for the validator:** distinguish the requested mode before checking duration, input count and reference roles. If a mode has no tested adapter, reject it with an actionable unsupported-mode error. An image-conditioned motion request still produces video; a slideshow is not a substitute for an unsupported request.

### Speech and independent timing

The [speech guide](https://aistudio.google.com/docs/speech-generation) documents single-speaker `speech_config` and a different two-speaker shape. Unary WAV is 24 kHz mono, 16-bit PCM. Streaming may return raw audio. REST responses expose audio in `steps[].content[]`; SDK convenience properties are not the wire contract.

**Implementation decision:** retain the verified single-prebuilt-voice path first, with measured speech independent of visual cuts. The current 2–14-second narration check is an application rule. It must not silently become a claimed provider limit or force one speech request per shot. Multi-speaker speech, voice design and replication need their own contract, consent/rights handling where applicable, adapter tests and account evidence before being advertised.

## 3. Lifecycle and media handling

The [Interactions background guide](https://aistudio.google.com/docs/background-execution) documents `background:true`, polling by interaction ID, terminal completed/failed/cancelled states, and cancellation with `POST /interactions/{id}/cancel`. A cancellation request can precede the observed state change. `background:true` with `store:false` is rejected. A cancellation response does not itself establish a zero charge.

The [Omni guide](https://aistudio.google.com/docs/omni) distinguishes raw REST `steps[].content[]` from SDK-only `output_video`. It also warns that interaction GET currently returns inline base64 even when creation requested URI delivery. A completed interaction's file may still be processing; wait for `ACTIVE` before download. Preserve an initial URI when supplied, and support bounded inline results during recovery.

The [Interactions overview](https://aistudio.google.com/docs/interactions-overview) gives paid interaction retention of 55 days by default, with 7/14/28/55-day options; free retention is one day. `previous_interaction_id` carries history, not all generation settings. Resend and pin the required settings. The [Files guide](https://aistudio.google.com/docs/files) separately documents 48-hour file retention, 20 GB per project and 2 GB per file, and describes the Files API as free. Interaction retention is not a durable artifact-storage policy.

**Implementation consequences:**

- Save the immutable request identity and accepted receipt before dependent work. Recovery polls the accepted job; an uncertain submission is held for reconciliation instead of creating another paid job.
- Validate returned receipt identity, expected media type, content size and download location. Distinguish interaction completion, file readiness, successful download, decoded media validity and creative acceptance.
- Copy accepted artifacts into application-controlled storage with digests and provenance before provider expiry. Preserve the application’s existing tenant and credential pins.
- Keep native generated audio, narration and the final mix as explicit tracks. A textual request for no speech is not proof of a silent output; decide whether to discard, mute or mix the provider track and verify the result.
- The model card specifies 24 fps, while the proposed product export is 30 fps. Normalize with a documented frame/timebase policy and verify duration and speech synchronization after conversion. Do not interpret source frame counts as 30-fps timeline counts.

## 4. Pricing evidence and reservation design

Source: [official Standard pricing](https://aistudio.google.com/docs/pricing). USD per one million tokens; no negotiated discounts assumed.

| Model / component | Through 31 Dec 2026 | From 1 Jan 2027 |
| --- | ---: | ---: |
| Flash 3.8 input | $0.75 | $1.50 |
| Flash 3.8 output, including thinking | $3.75 | $7.50 |
| Flash 3.8 TTS text input | $0.50 | $1.00 |
| Flash 3.8 TTS audio output | $9.00 | $18.00 |
| Omni 1.2 input text/image/video | $1.50 | No announced change in retrieved table |
| Omni 1.2 output text | $9.00 | No announced change in retrieved table |
| Omni 1.2 output video | $12.00 | No announced change in retrieved table |

TTS uses 25 audio tokens/second. Omni video output rates are 1,931 tokens/s at 360p; 5,792 at 720p; 8,688 at 1080p; and 17,376 at 4K. Therefore 720p video output alone is `5,792 × 12 / 1,000,000 = $0.069504` per second. Input and text output are separate. Provider invoice minimums, rounding and the exact timezone of the announced price boundary are not established here.

**Derived implications for Cutline:**

1. The current 8-cent reservation is application headroom, not the documented price. Reserve each permitted cost component and retain uncertain exposure. Local cent rounding should be explicit and must not be described as provider rounding.
2. A new quote must pin model, service tier, rate version, requested whole seconds, input/output limits, reference charges, retry allowance and expiry. Quotes crossing the January price change need a documented policy; using the higher announced rate conservatively is a product decision.
3. Ten seconds of TTS audio output is $0.00225 at the December rate and $0.00450 at the January rate, excluding text input. However, the documented 16,384-output-token serving limit permits $0.147456 of December audio output or $0.294912 in January. Consequently the current 10-cent reservation is not a general ceiling for arbitrary long speech. A wider narration contract needs an enforceable output bound or a larger conservative reservation.
4. A future multimodal critic using Flash would be an additional paid request, including video/image input. It does not become free because the planner already uses that model. No separate reference-generation model is selected or priced by this dossier.

### Failed, rejected and polled requests

The [billing FAQ](https://aistudio.google.com/docs/billing#am-i-charged-for-failed-requests) says HTTP 4xx/5xx requests and prompt-blocked, no-candidate responses are unbilled; quota can still be consumed. It distinguishes safety/streaming cases in which inputs or earlier chunks can be charged. Usage metadata does not always indicate whether listed input tokens were actually charged. `GetTokens` is documented as free.

Those examples use `generateContent`/stream finish reasons. They do **not** establish the charge for an accepted Omni background job that later fails or is cancelled. Interaction GET billing and invoice reconciliation details remain unverified. Files API pricing does not prove every Interactions operation is free. Preserve pending exposure until the applicable billing outcome is evidenced.

## 5. Account and documentation gaps

The [rate-limit guide](https://aistudio.google.com/docs/rate-limits) says quotas apply per provider project, not per key; daily request quotas reset at midnight Pacific. Published Omni Standard tiers are 8 RPM/40 RPD, 16 RPM/200 RPD and 40 RPM/2,000 RPD; free-tier video is unavailable. Actual capacity must be checked in the account. An RPM value is not a concurrent-job limit.

The [available-regions list](https://aistudio.google.com/docs/available-regions) includes India. The user's timezone does not prove the deployment region or project eligibility. Regional availability and mode-specific restrictions require their own checks.

| Missing evidence | Owner role | Behavior until resolved |
| --- | --- | --- |
| Exact project, paid tier, model access and region for the pinned credential | Account owner + release engineer | Hold live dispatch; retain redacted evidence, never keys |
| Project-level quota mapping across account/workspace keys | Platform engineer | Do not claim key-level limits enforce shared project quota |
| Active text/TTS/video quotas and maximum concurrent Omni jobs | Account owner + provider adapter owner | Keep account capability unverified; define local limits separately |
| Voice availability on the actual TTS request and locale | Audio owner | Do not advertise untested voice/multi-speaker options |
| Async failure/cancel billing, interaction polling charges, invoice minima/rounding | Billing owner | Retain conservative exposure; reconcile from redacted receipts/billing evidence |
| Omni seed support | Provider adapter owner | Reject seed-dependent requests |
| `Api-Revision` requirements across the exact chosen endpoints | Provider adapter owner | Pin a tested adapter contract; do not copy generic headers blindly |
| Successful requests, full-motion quality, identity consistency and speech quality | QA + creative reviewer | Offline pass is not a live quality pass |

Two documentation conflicts require care. The Omni model card lists a 65,536 output-token limit, whereas the duration contract permits 15 seconds and pricing assigns 5,792 tokens per 720p second. The token-limit field's media scope is therefore unclear; do not derive a shorter video maximum from it. The Omni guide explicitly places REST media in `steps`, although a REST example uses SDK-style `output_video`. Follow the explicit wire-format description and confirm a redacted response in the approved smoke test. These uncertainties do not justify inventing account support.

## 6. Minimal proposed paid validation for T18 — not authorized

This is a provider contract check, not the full end-to-end quality benchmark or a substitute for three representative final videos. It requires a separately approved candidate SHA, frozen request JSON, account evidence, bounded quote and cumulative budget. The existing proposed T18 envelope is not authorization; if this check is included, its exposure must be counted in that envelope rather than added silently.

| Check | Maximum new paid creates | Expected evidence |
| --- | ---: | --- |
| Planner | 1 | Legal structured response and usage; no forced four-beat schema |
| Single-voice TTS | 1 | Completed interaction ID, one valid WAV, measured duration and usage |
| Text-to-video, 3s, 720p, portrait | 1 | Persisted receipt; status progression; decoded motion/audio; delivery behavior |
| Two subject-reference images, 3s, same output format | 1 | Reference digests/roles; receipt; decoded video and human reference assessment |

**Request budget:** at most four paid creates, zero paid retries, zero critic/reference-generator calls. Proposed aggregate application exposure cap: **$2.50**, subject to a validated worst-case quote before approval. The two video outputs alone quote at $0.417024 using the retrieved rate; this is not the total bill. If all allowed input/output cannot be bounded beneath the cap, the smoke remains blocked; do not reduce the reservation to fit it.

**Polling budget proposed by the application:** at most 60 interaction polls per video, five-second initial interval with bounded backoff, ten-minute wall deadline; at most 12 file-readiness polls per output. These are proposed workload bounds, not provider guarantees. A timeout leaves the known receipt available for reconciliation and is not permission to resubmit. Read-operation charging remains an open quote input.

Stop new creates immediately on unrecognized receipts, shape mismatch, unexpected charge/exposure, an unsupported parameter, safety rejection, unresolved submission, output corruption or a failed account prerequisite. Persist redacted IDs, requested model, response model if returned, timing, usage, file digest and billable status. No raw private media, keys or personal billing information belongs in the public issue. The complete T18 benchmark still needs diverse final videos and independent creative review after the provider contract is demonstrated.

## 7. What this research unblocks and what remains open

This evidence unblocks offline design of a mode-aware manifest validator, separated audio/visual timing, a versioned estimator and fixtures for accepted/pending/failed/cancelled interactions, inline results, processing files and expired assets. These fixtures prove software behavior against stated contracts; they do not prove live provider availability.

The execution manifest should pin capability evidence ID/digest, model identifier, endpoint/API version, adapter revision, exact mode/options, immutable reference digests, quote version and authorization. A saved run must not be reinterpreted when documentation or pricing changes.

**Issue #63 remains open:** account evidence, independent review, approved response evidence and billing uncertainties have not been resolved. No provider call, deployment, merge or production mutation was performed for this dossier. Advanced video modes, custom voices, paid reference generation and critics remain separate implementation/account decisions rather than inferred launch features.

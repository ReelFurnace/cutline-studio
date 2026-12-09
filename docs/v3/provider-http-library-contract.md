# Controlled provider HTTPS library — live integration remains disabled

**Date:** 9 December 2026 (Asia/Kolkata). Related tasks: [#80](https://github.com/ReelFurnace/cutline-studio/issues/80), [#85](https://github.com/ReelFurnace/cutline-studio/issues/85), [#88](https://github.com/ReelFurnace/cutline-studio/issues/88), [#104](https://github.com/ReelFurnace/cutline-studio/issues/104), and [#63](https://github.com/ReelFurnace/cutline-studio/issues/63).

## Delivered boundary

`cutline/v3/provider_http.py` is a library for controlled HTTPS requests. Importing or constructing it performs no provider request. The default is disabled. It has no API route, worker registration, environment-variable enable switch, permit issuer, credential implementation or durable permission authority.

Its `offline_fixture` property is false. The existing `OmniAdapter` accepts only explicit offline fixture transports and therefore rejects this class. This increment does not bridge that boundary or make a live generation path available.

All tests inject responses and failures through an in-process opener. No external HTTP request, provider account lookup, credential lookup outside a fixture, billable operation or live media validation occurred.

## Authority required before any network operation

A trusted integration must supply all of the following:

1. An explicit enable flag and authenticated `TrustedScope`.
2. A permit issuer that returns an immutable permit for the exact scope, operation, request fingerprint, original credential version and provider account.
3. An atomic, durable single-use permit claim. This must be connected to the existing spending ledger, exact graph claim, cancellation state, admission capacity and supervisor dispatch guard before a production caller exists.
4. A credential resolver that returns the original immutable key version for that scope and provider account, based on verified account evidence.

The request fingerprint covers the exact method, canonical allowlisted URL, raw-body hash, API revision and headers, credential/account pins, timeout, response-size limit and redirect policy. A changed body, scope, key, endpoint, method or resource envelope needs another permit. A permit's validity is at most ten minutes, and it is rechecked after credential resolution and immediately before dispatch.

The caller consumes the permit before opening the network. This class also prevents same-process reuse with a bounded cache, but that cache is not durable authority and cannot prevent replay across process restarts by itself. A missing or failed claim refuses dispatch; no default callback approves it. The module creates no new financial ledger and never releases a reservation.

The credential resolver is trusted code, not proof that a named provider account owns a key. That fact still requires #63 account evidence. The resolver must preserve immutable key-version semantics. Raw keys are excluded from credential representations and public errors, added only to the outgoing `x-goog-api-key` header, and never accepted through request headers or URLs.

## Network policy

Only the exact HTTPS Google origin and these operations are allowed:

| Operation | Method and resource |
| --- | --- |
| Create | `POST /v1beta/interactions` |
| Poll original receipt | `GET /v1beta/interactions/{receipt}` |
| Cancel original receipt | `POST /v1beta/interactions/{receipt}/cancel` with `{}` |
| File readiness | `GET /v1beta/files/{file_id}` |
| Download original file | `GET /v1beta/files/{file_id}:download?alt=media` |

Other hosts, schemes, ports, query parameters, fragments, user-info, traversal, encoded path separators and extra resources fail locally. An allowed operation must match its exact method. GET bodies and arbitrary cancellation payloads are rejected. Create bodies are bounded strict JSON; the upstream versioned request builder remains responsible for model/profile semantics.

The default opener disables environment proxies and redirect handling. It verifies the certificate chain and hostname, requires at least TLS 1.2, and requests HTTP/1.1. The TLS context is constructed without inheriting `SSLKEYLOGFILE`; key logging is explicitly disabled. There are no automatic transport retries or fallback keys.

Only the pinned API revision, JSON content type and operation-specific Accept header may enter through `TransportRequest`. Compression is disabled. Incoming compressed bodies, ambiguous lengths, duplicate or control-bearing headers, changed final URLs and redirect statuses are rejected. Only normalized content type, content length and a bounded numeric Retry-After value are returned to the adapter; cookies and arbitrary response headers are discarded.

## Resource and outcome behavior

Request bodies are limited to 64 KiB. Response limits cannot exceed the adapter's 90 MiB JSON or 64 MiB media bounds. The reader uses at most 64 KiB chunks and stops at the configured maximum plus one byte to detect undeclared overflow. Declared oversize responses fail before reading their body. Declared lengths must match the observed bytes.

Media streams into a private canonical directory using an anonymous temporary file. Storage preflight occurs before network dispatch. The directory must not be symlinked or accessible to group/other users. The temporary file is closed and removed on success, failure or partial response. The final return uses bounded bytes for compatibility with the existing adapter; this does not eliminate the final bounded in-memory copy.

`HTTPTransportError.public()` distinguishes `not_sent` from `uncertain`. A local validation, authority, credential or storage refusal before `open()` is definitely unsent by this transport. Once `open()` begins, timeouts, connection failures, malformed/partial responses and later local errors are treated as uncertain. An injected opener cannot downgrade a started attempt to definitely unsent. HTTP error responses retain their observed status and bounded body for the adapter; a 4xx/5xx response does not establish the charge for an accepted asynchronous operation.

No failure authorizes automatic retry or financial release. Existing provider-journal and ledger recovery remain the authority for those decisions.

## Deadline limitation and explicit remaining gate

The transport passes a bounded socket timeout and checks an overall monotonic deadline before opening, between every chunk and after each read. Tests demonstrate rejection of delayed chunks and refusal when local preparation consumes the deadline.

**These checks are not a strict killable wall-time guarantee.** Standard synchronous DNS resolution, connection setup or a slow blocking HTTP parser can remain inside a call between checks. Socket timeouts apply to blocking operations and do not prove a hard deadline over the entire request. The capability report therefore exposes `strict_wall_time_qualified: false` and `production_qualified: false`.

Before live bridge implementation, place network work inside a killable transport process/envelope that includes DNS, connection setup, upload, headers, body and cleanup. Verify that deadline expiration terminates and joins that worker, prevents delayed dispatch after a refusal, keeps an already-started outcome uncertain, and cannot leak secrets through process arguments, environment, logs or crash output. A thread future timeout alone is insufficient because its worker can continue sending afterward.

The existing offline-only adapter bridge remains closed until that test evidence, account/pricing evidence, durable permit integration and separately approved live contract checks are available. This limitation is an explicit release gate, not a claim that the transport is production qualified.

## Tests and primary references

`tests/test_v3_provider_http.py` covers default refusal, missing authority, exact request/scope pins, expiring/replayed permits, atomic claim failure, original credential retention, safe errors, URL/header/body abuse, redirect denial, bounded streams, oversize and partial bodies, slow chunks, local deadlines, response cleanup, private media spooling, TLS configuration and secret-safe response headers. Every opener is injected; TLS configuration is inspected without connecting.

Run with `python -m unittest discover -s tests -p 'test_v3_provider_http.py' -v` in the repository's test environment. Combine it with the provider-adapter and costing suites when integrating.

Primary references checked 9 December 2026:

- [Google Interactions request reference](https://aistudio.google.com/api-reference/interactions-api/create-interaction) and [background execution](https://aistudio.google.com/docs/background-execution) for the raw API and pinned revision examples.
- [Google Omni guide](https://aistudio.google.com/docs/omni) for URI/inline media behavior and Files readiness.
- [Python 3.12 urllib.request](https://docs.python.org/3.12/library/urllib.request.html) for proxy/redirect handlers and the scope of blocking-operation timeouts.
- [Python 3.12 ssl](https://docs.python.org/3.12/library/ssl.html) for verified client contexts and the `SSLKEYLOGFILE` behavior of `create_default_context()`.

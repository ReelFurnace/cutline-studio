# Independent review: disabled provider HTTPS library

## Verdict and exact scope

Reviewed candidate: `f7d8676997f2ed339eed79d89d8c9e9b6358f71d`, including all three introduced files: `cutline/v3/provider_http.py`, its contract document, and the supplied transport regressions. Related request/response dataclasses, `TrustedScope`, adapter call construction and adapter transport gating were inspected to assess the boundary.

**No blocking defect was confirmed for merging this disabled library into development.** This verdict does not approve enabling network dispatch, wiring the library into a worker, paid account validation, or production deployment. Source search found no application route or worker importing the module. `ControlledHTTPTransport` defaults to disabled, and its `offline_fixture=False` is rejected by the current `OmniAdapter` bridge.

The review was independent of the implementation. Production source was not changed. Four additional review probes were added as reusable tests; all response handlers are mocked and external socket/DNS entry points are forbidden by the probe harness.

## Authorization and original pins

An enabled transport still requires an authenticated `TrustedScope`, a permit issuer, an atomic claim callback and an original-credential resolver. There is no permissive fallback. The permit matches the complete request fingerprint, operation, scope, credential version and provider account. Its lifetime is bounded to ten minutes and is checked again after local preparation and permit claim.

The fingerprint includes exact method/allowlisted URL, body bytes, API revision/headers, both pins, resource limits and redirect policy. Altered scope, body, timeout, maximum bytes or key version changes the identity. User-provided key headers are not allowed; the resolved key is added only at dispatch.

The process-local consumed-permit set is bounded and prevents replay inside one instance. It is correctly described as an additional safeguard, not durable authority. The new independent probe uses a small SQLite claim callback to make two independent transport instances contend for one permit. Exactly one reaches its injected opener. A newly constructed instance also refuses the already claimed permit. This exercises the callback contract; it does not implement or qualify the production graph/financial authority.

A second probe commits that test claim and then raises an acknowledgement-loss error. No opener runs; a later instance cannot replay the claim. The error remains `not_sent` for this transport and still explicitly refuses automatic retry or reservation release. A failed or uncertain local claim therefore cannot be repurposed as permission for another POST.

The resolver's returned metadata is trusted code, not proof that a key belongs to a named Google account. #63 account evidence and an immutable server-owned resolver remain required. A future bridge must derive permits from the actual graph claim, complete quote, retained spend ledger, cancellation state and current global dispatch fence. Arbitrary request parameters must never create those capabilities.

## Endpoint, TLS and redirect boundary

Request validation accepts only exact HTTPS Google URLs for the narrow create, original-operation poll/cancel, file-state and media-download operations. Other schemes, authority forms, ports, query additions, fragments, path traversal and encoded separators cannot match the allowlist. Methods are bound to operations; GET bodies and nonempty cancellation payloads are rejected. Create JSON is size/depth bounded, rejects duplicate keys/nonfinite values/invalid Unicode, and retains an exact raw-body digest. Upstream preparation remains responsible for model/profile semantics.

The default opener disables environment proxies, refuses redirect requests, verifies hostname/certificate chain, requires TLS 1.2 or later and explicitly disables TLS key logging. An independent test ran the actual default urllib handler chain with an injected HTTPS response handler and socket I/O forbidden. A 302 with a foreign Location produced one original-origin request, then `REDIRECT_DENIED`; no second request or key-bearing redirect occurred.

The injectable opener is a trusted testing/integration boundary. A future caller must use the reviewed default or a separately reviewed equivalent; checking the final URL cannot undo a key leak caused by a malicious custom opener. No public route currently accepts an opener or transport object.

## Streaming, storage and error behavior

Request, JSON-response and media-response sizes are bounded. Responses use bounded `read1` chunks, detect an undeclared overflow with at most one byte beyond the configured limit, reject declared oversize before reading and require declared lengths to match. Header parsing rejects duplicates, ambiguous lengths, control characters, unsupported compression and excessive fields. Only normalized transport headers are returned; arbitrary server headers and cookies are dropped.

Media uses an anonymous temporary file in a canonical private directory, with disk preflight before dispatch and cleanup in `finally`. The additional symlink probe verifies an actual alias is rejected before permit claim or opener use and creates no spool content. The final returned media bytes still require a bounded in-memory copy; the implementation and documentation state that limitation.

Once `open()` begins, any timeout, malformed response, partial body, redirect or later local failure is uncertain. An opener cannot downgrade that started attempt to definitely unsent. An HTTP error retains its observed status without claiming that no charge occurred. Error messages and public classifications use fixed strings; raw credentials, URLs, response bodies and underlying exception text are not placed in public errors. Request/response body and credential dataclass representations exclude their sensitive values.

## Explicit gates that remain open

The documented checked deadline is not a killable wall-time envelope. DNS, connection setup, upload, header parsing, blocking reads or cleanup can remain inside a synchronous call between checks. The class correctly reports `strict_wall_time_qualified=False` and `production_qualified=False`. A killable subprocess/envelope and evidence that termination prevents delayed dispatch remain mandatory before a live bridge exists.

This review also does not establish live provider response compatibility, entitlement, pricing/billing behavior, complete financial reconciliation, aggregate deployment resource capacity or production credential provenance. No live account request, real provider credential, media download or paid operation was used. Related broad work packages must remain open where those acceptance items are pending.

## Verification record

| Verification | Result |
| --- | --- |
| Supplied `test_v3_provider_http` suite, exact candidate | 31 tests passed in 0.019 seconds |
| Independent two-instance/restart durable claim probe | One opener invocation; competing and restarted instances refused |
| Independent committed-claim/lost-ack probe | No opener invocation; later replay refused; reservation release remained false |
| Independent real urllib redirect-chain probe | Foreign redirect refused after one injected original request; socket/DNS I/O forbidden |
| Independent actual symlink spool probe | Refused before claim/network; destination stayed empty |
| All four independent probes | 4 tests passed in 0.024 seconds |

Commands:

```sh
python -m unittest discover -s tests -p 'test_v3_provider_http.py' -v
python -m unittest discover -s tests -p 'test_v3_provider_http_review.py' -v
```

The execution environment supplied the repository's cryptography dependency through its test dependency path. Neither command used the browser fixture or a user browser session. Exact-candidate combined CI remains the integration owner's next gate.

"""One synthetic #73 signed-step comparison; not a live response adapter.

Run from the repository root: python -B -m tools.v3_prism_signed_fixture
"""
from cutline.v3.execution import canonical
from cutline.v3.provider_adapters import _json as strict_interaction
from tools import v3_prism_projection as prism


# Local fixture bound, not a documented provider size or encoding guarantee.
MAX_SIGNATURE_BYTES = 16384


def _signed_text(raw):
    """Strip only the reviewed prefix. Never inspect meaning or reuse as history."""
    if type(raw) is not bytes:
        raise ValueError("Expected fixture bytes")
    data = strict_interaction(raw, prism.MAX_FIXTURE_BYTES)
    match data.get("steps"):
        case [{"type": "thought", "signature": str(signature), **other}, output]:
            if (other not in ({}, {"summary": []}) or not 1 <= len(signature) <= MAX_SIGNATURE_BYTES
                    or not signature.isascii() or not signature.isprintable() or " " in signature):
                raise ValueError("Unexpected synthetic thought fields")
        case _:
            raise ValueError("Expected a signed thought before one synthetic output")
    # Never zero or subtract thinking tokens when removing the transport step.
    text = prism._fixture_text({**data, "steps": [output]})
    usage = data["usage"]
    if not usage["total_thought_tokens"]:
        raise ValueError("Expected explicit positive synthetic thought usage")
    return text, usage


def assess_signed_fixture(raw):
    """Return only redacted evidence; even an accepted fixture cannot be dispatched."""
    text, usage = _signed_text(raw)
    request, result = prism.evaluate(text)
    if (result.dispatch_authorized or result.outcome not in {"valid_draft", "rejected"}
            or result.outcome == "valid_draft" and "SOURCE_REVIEW_REQUIRED" not in result.review_requirements):
        raise ValueError("Unexpected Director outcome or review state")
    attempt = result.attempts[0]
    return {"provenance": attempt.provenance, "request_sha256": prism.fingerprint(request)["body_sha256"],
            "text_sha256": attempt.response_digest, "outcome": result.outcome,
            "issues": [i.code for i in result.issues], "review": list(result.review_requirements),
            "fixture_usage": usage, "local_attempts": result.model_calls, "provider_requests": 0,
            "dispatch_authorized": result.dispatch_authorized, "invoice_ceiling": None}


def main():
    # Fixed hand-authored candidate, marker and invented counters, not a receipt.
    _, control = prism.prism()
    reply = {"id": "fixture_prism_1", "object": "interaction", "model": prism.MODEL,
             "status": "completed", "service_tier": "standard",
             "steps": [{"type": "thought", "signature": "synthetic_marker"},
                       {"type": "model_output", "content": [{"type": "text", "text": canonical(control)}]}],
             "usage": {"total_input_tokens": 5000, "total_output_tokens": 2500, "total_thought_tokens": 100,
                       "total_cached_tokens": 0, "total_tool_use_tokens": 0, "total_tokens": 7600}}
    report = assess_signed_fixture(canonical(reply).encode())
    if report["outcome"] != "valid_draft":
        raise ValueError("Prism control no longer reaches held review")
    print(canonical(report))


if __name__ == "__main__":
    main()

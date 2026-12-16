"""One #73 prism Interactions projection. No provider client, key, ledger or send.

Run from the repository root: python -B -m tools.v3_prism_projection
"""
from hashlib import sha256
import json
from pathlib import Path

from cutline.v3 import director
from cutline.v3.director_journal import _repairable_candidate_findings
from cutline.v3.execution import canonical, digest_json
from cutline.v3.provider_adapters import API_REVISION, INTERACTIONS, _json as strict_interaction
from cutline.v3.registry import offline_profiles


FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "v3_director"
MODEL = "gemini-3.8-flash"
OUTPUT_LIMIT = 8192  # Combined text and thoughts. Not a byte limit or a spending cap.
MAX_FIXTURE_BYTES = 524288
PROFILE = "prism-interactions-projection-v2"
HEADERS = (("Api-Revision", API_REVISION), ("Content-Type", "application/json"), ("Accept", "application/json"))


def prism():
    """Rebuild the same hand-authored contrast as the saved Director reader."""
    packet = json.loads((FIXTURES / "prism-claims-v1.json").read_bytes())
    corpus = json.loads((FIXTURES / "corpus.json").read_bytes())
    case = next(c for c in corpus["cases"] if c["id"] == packet["base_case"])
    brief = {**case["brief"], "brief": packet["brief"], "sources": packet["sources"]}
    control = case["candidate"]
    control["claims"] = packet["claims"]
    control["manifest"]["shots"][2]["prompt"] = packet["comparison_shot"]
    control["manifest"]["audio"][0]["text"] = packet["narration"]
    if digest_json(control) != packet["control_response_sha256"]:
        raise ValueError("Prism control changed")
    return brief, control


def _project_schema(node):
    """Project a *copy* into the documented subset. Unknown keywords stop review."""
    result = {}
    for key, value in node.items():
        if key == "properties":
            result[key] = {name: _project_schema(child) for name, child in value.items()}
        elif key == "items":
            result[key] = _project_schema(value)
        elif key in {"type", "required", "additionalProperties", "enum"}:
            result[key] = value
        elif key in {"minimum", "maximum", "minItems", "maxItems"}:
            # Google documents that range/item bounds expand constrained decoding's
            # grammar. Keep them in the original Director contract and validation,
            # not in this provider schema. The request token limit is unchanged.
            continue
        elif key == "const" and value == director.RESPONSE_VERSION:
            result.update(type="string", enum=[value])
        elif key not in {"$schema", "pattern", "minLength", "maxLength", "uniqueItems"}:
            raise ValueError("Unreviewed Director schema keyword")
    if "enum" in result and "type" not in result and all(type(x) is str for x in result["enum"]):
        result["type"] = "string"
    return result


def body_bytes(request):
    """Exact UTF-8 POST body, not the internal journal digest or HTTP headers."""
    if type(request.attempt) is not int or request.attempt != 1 or request.prompt_version != "cutline.director.v3.2":
        raise ValueError("Only first-attempt Director v3.2 is covered")
    return canonical({
        "model": MODEL, "service_tier": "standard",
        "background": False, "store": False, "stream": False,
        "system_instruction": request.system_message, "input": request.user_message,
        "generation_config": {"max_output_tokens": OUTPUT_LIMIT, "thinking_level": "low",
                              "thinking_summaries": "none"},
        "response_format": {"type": "text", "mime_type": "application/json",
                            "schema": _project_schema(request.response_schema)},
    }).encode("utf-8")


def fingerprint(request):
    body = body_bytes(request)
    return {"profile": PROFILE, "method": "POST", "url": INTERACTIONS,
            "headers": dict(HEADERS), "model": MODEL, "max_output_tokens": OUTPUT_LIMIT,
            "director_prompt_sha256": request.prompt_digest, "brief_sha256": request.brief_digest,
            "body_bytes": len(body), "body_sha256": sha256(body).hexdigest()}


def evaluate(hand_authored_text):
    """One offline callback; use real local validation, not provider schema alone."""
    brief, _ = prism()
    expected = json.loads((FIXTURES / (PROFILE + ".json")).read_bytes())
    requests = []

    def supplied(request):
        if requests or fingerprint(request) != expected:
            raise ValueError("Unreviewed prism projection")
        requests.append(request)
        return hand_authored_text

    result = director.plan_draft(
        brief, model=supplied, capabilities=offline_profiles(), max_model_calls=1, correction_limit=0,
        provenance="hand_authored_fixture", candidate_findings=_repairable_candidate_findings)
    if len(requests) != 1 or result.model_calls != 1:
        raise ValueError("Unreviewed prism request or callback count")
    return requests[0], result


def evaluate_fixture_interaction(raw):
    """Strictly limited synthetic example, not a production response parser.

    Accept only the single text step and explicit counters exercised here.
    Unknown provider shapes require review, never a retry or inferred price.
    """
    return evaluate(_fixture_text(strict_interaction(raw, MAX_FIXTURE_BYTES)))


def _fixture_text(data):
    """Common synthetic envelope checks after strict, bounded JSON decoding."""
    fixed = {"id": "fixture_prism_1", "object": "interaction", "model": MODEL,
             "status": "completed", "service_tier": "standard"}
    if data.keys() != fixed.keys() | {"usage", "steps"} or any(data[k] != v for k, v in fixed.items()):
        raise ValueError("Unexpected fixture identity, status or response fields")
    usage = data["usage"]
    fields = {"total_" + key + "_tokens" for key in ("input", "output", "thought", "cached", "tool_use")}
    if (not isinstance(usage, dict) or usage.keys() != fields | {"total_tokens"}
            or any(type(n) is not int or n < 0 for n in usage.values())
            or usage["total_cached_tokens"] or usage["total_tool_use_tokens"]
            or not 1 <= usage["total_input_tokens"] <= 1048576 or not usage["total_output_tokens"]
            or usage["total_output_tokens"] + usage["total_thought_tokens"] > OUTPUT_LIMIT
            or usage["total_tokens"] != sum(usage[k] for k in fields)):
        raise ValueError("Unexpected synthetic usage")
    match data["steps"]:
        case [{"type": "model_output", "content": [{"type": "text", "text": str(text), **part}], **step}] if not part and not step:
            return text
        case _:
            raise ValueError("Expected one synthetic text response")


def main():
    _, control = prism()
    request, result = evaluate(canonical(control))
    if result.outcome != "valid_draft" or "SOURCE_REVIEW_REQUIRED" not in result.review_requirements:
        raise ValueError("Prism control no longer reaches held review")
    print(canonical({**fingerprint(request), "outcome": result.outcome, "review": result.review_requirements,
                     "provenance": result.attempts[0].provenance, "provider_requests": 0,
                     "dispatch_authorized": result.dispatch_authorized, "invoice_ceiling": None}))


if __name__ == "__main__":
    main()

"""Read-only, networkless assessment of one authenticated owner-test quarantine.

From an exact installed build, run in a network namespace with only loopback:
unshare -Urn env -i /path/to/venv/bin/python -I -B -S runtime/operators/prism_owner_replay.py
No payloads, credentials, headers, or provider identifiers are printed.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import sys
import sysconfig

RUNTIME = Path(__file__).resolve().parents[1]
INSTALL = RUNTIME.parent
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_MAX = 524288
_SUFFIX = b"\nowner-test-quarantine-http-200-json"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _check(value):
    if not value:
        raise ValueError("Replay refused")


def _read_signed_reply(install, runtime_digest, operator_digest):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cutline.v3.costing import canonical
    from tools.private_prism_launch import binary, private, read, record
    private(install)
    host = record(install / "owner-test-enrollment", "host",
                  "candidate tree runtime operator instance workspace controls settings receipt "
                  "owner settings_sha256 receipt_sha256")
    _check(host["runtime"] == runtime_digest and host["operator"] == operator_digest)
    signed = read(install, "canonical-offer.json")
    decision = json.loads(signed)
    _check(type(decision) is dict and canonical(decision).encode("ascii") == signed)
    estimate = decision["schema"] == "cutline.director.owner-only-estimate-exception.v1"
    _check(estimate or decision["schema"] == "cutline.director.owner-only-supervised-s1.v1")
    authority = install / ("owner-test-estimate-authority" if estimate else "owner-test-authority")
    signature = binary(record(authority, "approval", "signature")["signature"], 64)
    Ed25519PublicKey.from_public_bytes(binary(host["owner"], 32)).verify(signature, signed)
    _check(all(host[name] == decision[name] for name in ("candidate", "tree", "runtime", "operator", "instance"))
           and type(decision["request_limit"]) is int and decision["request_limit"] == 1)
    offer_fields = ("job project version nonce issued expires terms_sha256 approved_cents project_available_cents "
                    + ("estimate_microusd risk_ack" if estimate else "invoice_max_microusd"))
    offer = record(authority, "offer", offer_fields)
    nonce = offer["nonce"]
    _check(type(nonce) is str and _HASH.fullmatch(nonce)
           and offer["version"] == decision["settings_version"]
           and all(offer[name] == decision[name] for name in ("job", "project", "terms_sha256")))
    controls, vault = Path(host["controls"]), Path(host["receipt"])
    for path in (controls, vault):
        private(path)
        _check(not path.is_relative_to(install) and not install.is_relative_to(path))
    _check(not controls.is_relative_to(vault) and not vault.is_relative_to(controls))
    binding = read(controls, "nonce-" + nonce, 512)
    parts = json.loads(binding)
    _check(type(parts) is list and len(parts) == 5 and parts[0] == "cutline.director.launch.v1"
           and all(type(x) is str and _HASH.fullmatch(x) for x in parts[1:])
           and parts[1] == host["instance"] and parts[3] == nonce
           and canonical(parts).encode("ascii") == binding and _sha(binding) == decision["pin"])
    _check(read(controls, "request-" + parts[4], 512) == binding
           and read(controls, "owner-test-intent-" + nonce) == signed)
    key = read(vault, "receipt.aes", 32)
    _check(len(key) == 32 and _sha(key) == host["receipt_sha256"])
    receipt = "owner-test-reply-" + nonce
    _check(not os.path.lexists(controls / (receipt + ".pending")))
    packet = read(controls, receipt, _MAX + 28)
    _check(28 < len(packet) <= _MAX + 28)
    raw = AESGCM(key).decrypt(packet[:12], packet[12:], binding + b"\n" + signed + _SUFFIX)
    _check(0 < len(raw) <= _MAX)
    return raw


def _text_part(raw):
    from cutline.v3.provider_adapters import _json
    from tools.v3_prism_projection import MODEL
    data = _json(raw, _MAX)
    _check(type(data) is dict and data.get("status") == "completed"
           and data.get("object") == "interaction" and data.get("model") == MODEL
           and data.get("service_tier", "standard") == "standard")
    steps = data.get("steps")
    _check(type(steps) is list and 1 <= len(steps) <= 8)
    # Thought signatures are opaque, never surfaced, copied into prompts, or interpreted.
    for thought in steps[:-1]:
        _check(type(thought) is dict and thought.get("type") == "thought")
    last = steps[-1]
    _check(type(last) is dict and last.get("type") == "model_output")
    parts = last.get("content")
    _check(type(parts) is list and len(parts) == 1)
    part = parts[0]
    _check(type(part) is dict and part.get("type") == "text"
           and type(part.get("text")) is str and part["text"])
    return part["text"]


def _assess(raw):
    from cutline.v3 import director
    from cutline.v3.director_journal import _repairable_candidate_findings
    from cutline.v3.registry import offline_profiles
    from tools import v3_prism_projection as prism
    from tools.v3_prism_quote import _wire

    report = {"kind": "recorded_response_offline", "reply_sha256": _sha(raw),
              "reply_bytes": len(raw), "provider_requests": 0,
              "dispatch_authorized": False, "billing_verified": False}
    try:
        text = _text_part(raw)
    except Exception:
        return {**report, "outcome": "unrecognized_response_envelope"}
    brief, _ = prism.prism()

    def recorded(request):
        # Require the exact installed, reviewed Prism request, not regenerated alternatives.
        _wire(request)
        return text

    result = director.plan_draft(brief, model=recorded, capabilities=offline_profiles(),
                                 max_model_calls=1, correction_limit=0,
                                 provenance="recorded_provider_response",
                                 candidate_findings=_repairable_candidate_findings)
    _check(not result.dispatch_authorized and result.model_calls == 1
           and result.outcome in {"valid_draft", "rejected"})
    return {**report, "outcome": result.outcome,
            "validation_codes": sorted({i.code for i in result.issues}),
            "review_requirements": list(result.review_requirements)}


def main():
    _check(sys.platform == "linux" and sys.flags.isolated and sys.flags.no_site
           and sys.flags.dont_write_bytecode and len(sys.argv) == 1
           and dict(os.environ) in ({}, {"LC_CTYPE": "C.UTF-8"}))
    links = {x.split(":")[0].strip() for x in Path("/proc/net/dev").read_text().splitlines()[2:]}
    _check(links == {"lo"})
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    sys.path[:0] = [str(RUNTIME), sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]
    from tools.private_prism_launch import bundle
    raw = _read_signed_reply(INSTALL, bundle(), _sha((RUNTIME / "operators/prism_owner_test.py").read_bytes()))
    report = _assess(raw)
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))
    return 0 if report["outcome"] == "valid_draft" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print('{"outcome":"replay_refused","dispatch_authorized":false,"provider_requests":0}')
        raise SystemExit(1) from None

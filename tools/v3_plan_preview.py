"""Validate a local V3 candidate with a synthetic, offline-only capability.

Usage: python tools/v3_plan_preview.py brief.json candidate.json
This is a planning fixture tool, not a video generator or provider client.
"""

import argparse
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cutline.v3.director import MAX_RESPONSE_BYTES, plan_draft
from cutline.v3.manifest import CapabilityProfile, ModeCapability


def _read(path, maximum):
    with Path(path).open("rb") as handle:
        return handle.read(maximum + 1)


def _strict_brief(raw):
    if len(raw) > 98_304:
        raise ValueError("Brief byte limit exceeded")

    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError("Duplicate JSON key")
            value[key] = item
        return value

    def constant(_):
        raise ValueError("Non-finite JSON number")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("brief", help="Local versioned creative brief JSON")
    parser.add_argument("candidate", help="Local director response envelope JSON")
    parser.add_argument("--quote-ceiling-usd", default="5.50", help="Synthetic quote constraint, not spending authorization")
    args = parser.parse_args(argv)
    try:
        brief = _strict_brief(_read(args.brief, 98_304))
        raw = _read(args.candidate, MAX_RESPONSE_BYTES)
        budget = Decimal(args.quote_ceiling_usd)
    except (OSError, ValueError, RecursionError, UnicodeError, InvalidOperation):
        print(json.dumps({"outcome": "invalid_local_input", "dispatch_authorized": False, "offline_only": True}))
        return 2
    profile = CapabilityProfile(
        profile_id="fixture-video", revision="fixture-1", provider="fixture", model="fixture-video",
        modes=(ModeCapability("text_to_video", 90, 450, 30, 0, 0),),
        output_usd_per_second=Decimal("0.08"),
    )
    result = plan_draft(
        brief, model=lambda request: raw, capabilities={profile.profile_id: profile},
        authorized_budget_usd=budget, max_model_calls=1, correction_limit=0,
        provenance="caller_supplied",
    )
    report = result.to_dict()
    report.update(offline_only=True, capability_authority="synthetic fixture; no account entitlement", actual_media_evaluated=False)
    print(json.dumps(report, sort_keys=True))
    return 0 if result.outcome == "valid_draft" else 2


if __name__ == "__main__":
    raise SystemExit(main())

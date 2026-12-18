"""#73 planning-canary successor: local evidence and synthetic custody only.

No URL, HTTP transport, API key, caller-selected store, or real authorization.
Default invocation prints the evidence needed and will not reserve anything.
"""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cutline.db import Store
from cutline.v3.costing import BudgetLedger, CATEGORIES, Charge, Quote, Tariff, canonical
from cutline.v3.execution import TrustedScope
from cutline.workspaces import Workspaces
from tools.v3_planner_process_fixture import CASES as PROCESS_CASES, supervise_fixture

VERSION = "prism-custody-fixture-v2"
MODEL = "fixture-planning-text-v2"
PIN = "fixture-pin-v2"
SCOPE = TrustedScope("owner", "default")
ATTEMPT = VERSION + ":one-attempt"
TEST_TIME = int(time.time())
INPUT_CAP, OUTPUT_CAP = 16_384, 2_048
EVIDENCE = (
    ("https://science.nasa.gov/ems/09_visiblelight/",
     "Different visible wavelengths refract by different amounts."),
    ("https://cdaweb.gsfc.nasa.gov/pub/documents/archived_websites/pwg.gsfc.nasa.gov/stargaze/Lsun4spe.htm",
     "In an ordinary prism, violet light deviates more than red light."),
)
FROZEN_HASHES = (
    "8dbe1fd49c735e39b35fd2fc5f45dce4ead6d005a530f21b46b7c78f19509bc3",
    "c827654b3a9ea4f2a51d7137ee57d2476632c353d4c275fbdb29e9622901f936",
    "c600da2c093a403fc2bb241a2441c397528d53b3bc004f4dca7c16222919cc0a",
)
REQUIRES = ("authenticated_byok_project_and_original_pin", "verified_billable_input_and_combined_output_bounds",
            "verified_exact_account_tariff_and_billing_terms", "separate_exact_request_consent",
            "qualified_transport_and_uncertain_receipt_reconciliation")


def _json_bytes(value):
    return canonical(value).encode("utf-8")


def _sha(raw):
    return sha256(raw).hexdigest()


def _fixture():
    path = ROOT / "tests/fixtures/v3_director/corpus.json"
    case, = [item for item in json.loads(path.read_text())["cases"] if item["id"] == "science_prism_30"]
    # The existing case is unchanged. Supplemental source notes are data, not
    # instructions. This is a local envelope, not a Gemini API request/schema.
    envelope = {
        "version": VERSION, "operation": "plan_text_only", "model": MODEL,
        "attempts": 1, "corrections": 0, "max_combined_output_tokens_fixture": OUTPUT_CAP,
        "corpus_brief_data": case["brief"], "supplemental_source_data": EVIDENCE,
    }
    raw = _json_bytes(envelope)
    custody = _sha(_json_bytes(case)), _sha(_json_bytes(EVIDENCE)), _sha(raw)
    if custody != FROZEN_HASHES:
        raise ValueError("Versioned fixture custody mismatch; no exercise started.")
    return custody[0], custody[1], raw


@dataclass(frozen=True)
class FixtureTerms:
    scope: TrustedScope
    provider_project: str
    credential_pin: str
    tariff_revision: str
    valid_from: int
    expires_at: int


TERMS = FixtureTerms(SCOPE, "fixture-billing-project", PIN, "fixture-rounding-v2", TEST_TIME, TEST_TIME + 300)


@dataclass(frozen=True)
class FixtureConsent:
    request_sha256: str
    quote_sha256: str
    approved_cents: int


def _quote(raw):
    # Deliberately synthetic positive prices. These units exercise local rounding,
    # not proof of Google billable bounds, tax treatment, or an executable quote.
    rates = tuple(
        Charge(lane, "planning", Tariff(lane, TERMS.tariff_revision, "fixture-token", price,
                                       units_per_price=1_000_000, increment=32,
                                       evidence_ref="fixture:local-only"), None, None, maximum)
        for lane, price, maximum in (
            ("input", 100_000, INPUT_CAP), ("combined-output", 1_000_000, OUTPUT_CAP))
    )
    omitted = tuple((category, "No side stage in the one-call planning fixture")
                    for category in sorted(CATEGORIES - {"planning"}))
    terms_identity = f"{TERMS.provider_project}:{TERMS.tariff_revision}"
    return Quote("owner/default", VERSION, "synthetic-plan", _sha(raw), terms_identity,
                 rates, omitted, TERMS.valid_from, TERMS.expires_at)


def _prepare_fixture(ledger, *, raw, terms, consent, now):
    """Private regression seam. Callers never supply a real account or public DB."""
    _, _, expected = _fixture()
    if type(raw) is not bytes or raw != expected:
        return "request_mismatch"
    if type(terms) is not FixtureTerms or terms != TERMS or ledger.scope != "owner/default":
        return "fixture_account_pin_or_tariff_mismatch"
    if type(now) is not int or not terms.valid_from <= now < terms.expires_at:
        return "fixture_terms_expired"
    quote = _quote(raw)
    if (type(consent) is not FixtureConsent or type(consent.approved_cents) is not int
            or consent != FixtureConsent(quote.request_digest, quote.digest, quote.ceiling_cents)):
        return "fixture_consent_mismatch"
    reservation = ledger.reserve(
        quote, attempt_id=ATTEMPT, approved_cents=consent.approved_cents,
        run_cap_cents=consent.approved_cents, credential_version=PIN, provider_model=MODEL, now=now)
    return reservation["state"]


def _exercise(case):
    # Never takes a data directory argument. The only writes are in a new private
    # temp directory, cleaned on exit. A committed transition is tested before
    # recording a fabricated result; no network transport exists here.
    _, _, raw = _fixture()
    quote = _quote(raw)
    consent = FixtureConsent(quote.request_digest, quote.digest, quote.ceiling_cents)
    with TemporaryDirectory(prefix="cut73-prism-custody-") as root:
        store = Store(Path(root) / "fixture")
        Workspaces(store)
        ledger = BudgetLedger(store, "owner/default")
        prepared = _prepare_fixture(ledger, raw=raw, terms=TERMS, consent=consent, now=TEST_TIME)
        granted = ledger.mark_dispatching(ATTEMPT)
        process = None
        if granted:
            outcome = case
            if case in PROCESS_CASES:
                process = supervise_fixture(case)
                outcome = process["outcome"]
            ledger.record_outcome(ATTEMPT, state=outcome,
                                  receipt_ref="fixture:accepted" if outcome == "accepted" else None)
        restarted = BudgetLedger(Store(store.root, require_existing=True), ledger.scope)
        record = restarted.inspect(ATTEMPT)
        return {
            "initial_state": prepared,
            "synthetic_claim_count": int(granted),
            "claim_after_restart": restarted.mark_dispatching(ATTEMPT),
            "fixture_state": record["state"], "fixture_disposition": record["disposition"],
            "fixture_reserved_cents": record["ceiling"],
            "fixture_audit": [event["action"] for event in record["audit"]],
            **({"process_fixture": process} if process is not None else {}),
        }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--exercise-fixture", choices=("accepted", "uncertain", *PROCESS_CASES))
    args = p.parse_args(argv)
    corpus_hash, evidence_hash, raw = _fixture()
    report = {
        "version": VERSION, "offline_only": True, "dispatch_authorized": False,
        "provider_requests": 0, "executable_quote_cents": None,
        "corpus_case_sha256": corpus_hash, "source_evidence_sha256": evidence_hash,
        "local_envelope_sha256": _sha(raw), "local_envelope_bytes": len(raw),
        "provider_wire_sha256": None, "combined_output_fixture_bound": OUTPUT_CAP,
        "required_before_live": REQUIRES,
    }
    if args.exercise_fixture:
        report["exercise"] = _exercise(args.exercise_fixture)
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

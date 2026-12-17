"""Hosted-only offline rehearsal of the #93 consumer contract.

No application imports this tool. It cannot return a ledger Quote, authorize
anything, reserve funds, mint a worker operation, or send a provider request.
Fixture cents and declarations are invented test values, not billing terms
or evidence of a real person's consent.
"""
from dataclasses import asdict, dataclass, field
import re

from cutline.v3.continuity import ContinuityError
from cutline.v3.execution import TrustedScope, canonical, digest_json
from cutline.v3.repair_quote_basis import RepairQuoteReader
from cutline.v3.repair_selection_journal import RepairSelectionVersion

SCHEMA = "cutline.fixture.repair-quote-receipt.v1"
TARIFF = "synthetic-repair-units.1"
ACKNOWLEDGEMENT = "I confirm the exact synthetic fixture quote; this is not a purchase."
_LIFETIME = 120
_SHA = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[a-zA-Z0-9_-]{1,80}")


def _require(condition, code="FIXTURE_REPAIR_QUOTE_HOLD"):
    if not condition:
        raise ContinuityError(code)


def _clock(now):
    _require(type(now) is int and 0 <= now <= 10**12 - _LIFETIME, "FIXTURE_REPAIR_CLOCK_HOLD")
    return now


@dataclass(frozen=True)
class FixtureReplacement:
    shot_id: str
    request_sha256: str
    capability_sha256: str
    conditioning_sha256: str
    synthetic_maximum_cents: int


@dataclass(frozen=True)
class FixtureRepairReceipt:
    scope: TrustedScope
    run_id: str
    edit_id: str
    selection_version: RepairSelectionVersion
    basis_sha256: str
    graph_sha256: str
    issued_at: int
    expires_at: int
    replacements: tuple[FixtureReplacement, ...]
    synthetic_maximum_cents: int
    schema_version: str = field(default=SCHEMA, init=False)
    fixture_tariff: str = field(default=TARIFF, init=False)
    is_paid_quote: bool = field(default=False, init=False)

    @property
    def digest(self):
        return digest_json(asdict(self))


@dataclass(frozen=True)
class FixtureConsent:
    receipt_sha256: str
    synthetic_ceiling_cents: int
    acknowledgement: str
    confirmed: bool


@dataclass(frozen=True)
class FixtureConsentMatch:
    receipt_sha256: str
    basis_sha256: str
    result: str = field(default="synthetic_match", init=False)
    real_consent: bool = field(default=False, init=False)
    provider_dispatch_authorized: bool = field(default=False, init=False)
    ledger_mutated: bool = field(default=False, init=False)


class SyntheticRepairQuoteConsumer:
    def __init__(self, store):
        self.reader = RepairQuoteReader(store)
        self.store = self.reader.store

    def _assemble(self, basis, issued_at):
        body = basis.document
        sources = body["historical_sources"]
        _require(bool(sources) and all(s["provenance"] == "synthetic_offline" and s["receipt_sha256"] is None
                                      for s in sources), "FIXTURE_REPAIR_MEDIA_REQUIRED")
        candidates = body["replacement_candidates"]
        _require(1 <= len(candidates) <= 96, "FIXTURE_REPAIR_NOT_PRICEABLE")
        replacements = []
        for row in candidates:
            frames = row["generation"]["duration_frames"]
            _require(type(frames) is int and 1 <= frames <= 100_000 and _ID.fullmatch(row["shot_id"])
                     and _SHA.fullmatch(row["effective_request_sha256"]), "FIXTURE_REPAIR_NOT_PRICEABLE")
            # A fixed positive software fixture tariff, deliberately unrelated
            # to any model, account, invoice or production provider rates.
            additional = 2 + (frames + 29) // 30
            replacements.append(FixtureReplacement(row["shot_id"], row["effective_request_sha256"],
                digest_json(row["capability"]),
                digest_json({"parents": row["conditioning_parents"], "references": row["references"]}),
                additional))
        _require(len(replacements) == len({row.shot_id for row in replacements}))
        return FixtureRepairReceipt(self.store.scope, body["run_id"], body["edit_id"],
            RepairSelectionVersion(**body["selection_version"]), basis.digest, body["graph_digest"],
            issued_at, issued_at + _LIFETIME, tuple(replacements),
            sum(item.synthetic_maximum_cents for item in replacements))

    def issue(self, run_id, *, now):
        now = _clock(now)
        with self.reader.repair.continuity._review_lock(), self.store.tx(False, share_reads=True, timeout=.25) as cx:
            cx.execute("PRAGMA query_only=ON")
            basis = self.reader._current_locked(cx, run_id)
            return self._assemble(basis, now)

    def verify(self, receipt, consent, *, now):
        now = _clock(now)
        _require(type(receipt) is FixtureRepairReceipt and type(consent) is FixtureConsent)
        _require(type(receipt.scope) is TrustedScope and receipt.scope == self.store.scope
                 and type(receipt.issued_at) is int
                 and type(receipt.expires_at) is int and 0 <= receipt.issued_at <= 10**12 - _LIFETIME
                 and receipt.expires_at == receipt.issued_at + _LIFETIME, "FIXTURE_REPAIR_QUOTE_HOLD")
        _require(receipt.issued_at <= now < receipt.expires_at, "FIXTURE_REPAIR_QUOTE_EXPIRED")
        _require(consent.confirmed is True and consent.acknowledgement == ACKNOWLEDGEMENT
            and type(consent.synthetic_ceiling_cents) is int and type(consent.receipt_sha256) is str
            and bool(_SHA.fullmatch(consent.receipt_sha256)), "FIXTURE_REPAIR_CONSENT_HOLD")
        with self.reader.repair.continuity._review_lock(), self.store.tx(False, share_reads=True, timeout=.25) as cx:
            cx.execute("PRAGMA query_only=ON")
            basis = self.reader._current_locked(cx, receipt.run_id, expected_selection=receipt.selection_version,
                                               expected_basis_sha256=receipt.basis_sha256)
            observed = self._assemble(basis, receipt.issued_at)
            try:
                _require(canonical(asdict(observed)) == canonical(asdict(receipt)))
            except (TypeError, ValueError, RecursionError):
                raise ContinuityError("FIXTURE_REPAIR_QUOTE_HOLD") from None
            _require(observed.digest == consent.receipt_sha256
                 and observed.synthetic_maximum_cents == consent.synthetic_ceiling_cents, "FIXTURE_REPAIR_CONSENT_HOLD")
            return FixtureConsentMatch(observed.digest, observed.basis_sha256)

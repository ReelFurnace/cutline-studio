"""#77 disposable counterexample: a complete #210 price calculation is not permission.

Run: python -B -m tools.v3_prism_admission
No input, account path, application route, provider client or pluggable transport.
"""
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import hmac
import json
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory
import time

from cutline.db import Conflict, Store
from cutline.workspaces import Workspaces
from cutline.v3.costing import BudgetLedger, CATEGORIES, Quote, QuoteInvalidated, Tariff, canonical, digest
from cutline.v3.request_prices import DOCUMENT, DOCUMENTED, Units, request_charges
from tools import v3_prism_projection as projection


BODY = "481909f1014f99777453314738b09f0a4a9bf3589856a0f4ff2e0395f3839b4a"
WIRE = "3fb07de0e97aca17020fe02ddf941179560ec1649e3e685280832d9ae1c47bef"
ATTEMPT = "fixture:prism:1"
SCOPE = "owner/default"
RUN = "fixture-prism"
EXCLUDED = tuple((k, "Only one text planning request in this fixture.")
                 for k in sorted(CATEGORIES - {"planning"}))


@dataclass(frozen=True)
class Terms:
    issued: int
    expires: int
    project: str = "fixture-project-1"
    credential: str = "fixture-key-version-1"
    revision: str = "fixture-revision-1"
    tariff: str = "fictional-1"
    input_micros: int = 1_000_001
    output_micros: int = 2_000_003


@dataclass(frozen=True)
class Approval:
    quote: Quote
    cap: int
    signature: bytes


def _wire(request):
    try:
        body = projection.body_bytes(request)
        fingerprint = digest(projection.fingerprint(request))
    except ValueError as error:
        raise QuoteInvalidated("Not the reviewed first attempt.") from error
    if len(body) != 17_676 or sha256(body).hexdigest() != BODY or fingerprint != WIRE:
        raise QuoteInvalidated("The reviewed #210 wire identity changed.")
    return body


def _quote(terms, tariffs, registry):
    # Bind the whole wire identity AND the current project/key/revision/terms.
    identity = digest({"wire": WIRE, "terms": asdict(terms) if terms else None})
    charges = request_charges("text", tariffs, Units(0, None, 1_048_576), Units(0, None, 8_192))
    issued = terms.issued if terms else int(time.time())
    return Quote(SCOPE, RUN, terms.revision if terms else "unverified", identity, registry,
                 charges, EXCLUDED, issued, terms.expires if terms else issued + 600)


class _LabLedger(BudgetLedger):
    """Keep the real reserve path. Revalidate inside its SQLite writer lock."""

    def __init__(self, lab):
        super().__init__(lab.store, SCOPE)
        self.lab = lab

    def _insert_reservation(self, cx, quote, attempt_id, run_cap_cents, credential_version,
                            provider_model, now):
        row = super()._insert_reservation(cx, quote, attempt_id, run_cap_cents,
                                          credential_version, provider_model, now)
        # Still before commit: failure rolls back BOTH tentative hold and audit.
        terms, _ = self.lab._current(quote, cx)
        if credential_version != terms.credential:
            raise QuoteInvalidated("Credential pin changed before reservation.")
        return row


class Lab:
    """One throwaway workspace, one fixed purchase identity and a fake signer."""

    def __init__(self):
        self.tmp = TemporaryDirectory()
        self._secret = token_bytes(32)
        self.callbacks = 0
        self.request, _ = projection.evaluate(projection.canonical(projection.prism()[1]))
        self._open(False)
        with self.store.tx() as cx:
            # A denied pre-claim never becomes an intent. Keep a separate, lab-only
            # tombstone so a restored old offer or a clock rewind cannot revive it.
            cx.execute("CREATE TABLE fixture_refusal (attempt TEXT PRIMARY KEY)")
            cx.execute("CREATE TABLE fixture_source (id INTEGER PRIMARY KEY CHECK(id=1), "
                       "terms TEXT NOT NULL, signature BLOB NOT NULL)")

    def _open(self, existing):
        self.store = Store(Path(self.tmp.name) / "account", require_existing=existing)
        Workspaces(self.store)
        self.ledger = _LabLedger(self)

    def reopen(self):
        self._open(True)

    def _sign(self, purpose, value):
        return hmac.digest(self._secret, canonical([purpose, value]).encode(), "sha256")

    @staticmethod
    def _source(cx):
        row = cx.execute("SELECT terms, signature FROM fixture_source WHERE id=1").fetchone()
        return (Terms(**json.loads(row[0])), row[1]) if row else None

    @property
    def source(self):
        with self.store.tx(False) as cx:
            return self._source(cx)

    @source.setter
    def source(self, value):
        with self.store.tx() as cx:
            cx.execute("DELETE FROM fixture_source")
            if value is not None:
                terms, signature = value
                cx.execute("INSERT INTO fixture_source VALUES (1, ?, ?)", (canonical(asdict(terms)), signature))

    def install_fiction(self, **changes):
        now = int(time.time())
        source = self.source
        previous = source[0] if source else Terms(now, now + 600)
        terms = replace(previous, **changes)
        self.source = terms, self._sign("terms", asdict(terms))

    def _read(self, cx=None):
        source = self._source(cx) if cx is not None else self.source
        if not source:
            raise Conflict("Public prices are not account terms.")
        terms, signature = source
        if not hmac.compare_digest(signature, self._sign("terms", asdict(terms))):
            raise Conflict("Unauthenticated fixture terms.")
        if (not all(isinstance(value, str) and value.startswith(prefix) and len(value) > len(prefix)
                    for value, prefix in ((terms.project, "fixture-project-"),
                                          (terms.credential, "fixture-key-version-"),
                                          (terms.revision, "fixture-revision-"),
                                          (terms.tariff, "fictional-")))
                or not all(type(rate) is int and rate > 0 for rate in (terms.input_micros, terms.output_micros))):
            raise QuoteInvalidated("Only complete fictional pin sets are supported.")
        return terms

    @staticmethod
    def _priced(terms):
        # Deliberately fictional USD rates, minima and increments for both lanes.
        prices = tuple(Tariff("fiction:" + name, terms.tariff, "token", rate, 1_000_000,
                              increment=128, minimum_units=64, evidence_ref="fixture:only")
                       for name, rate in (("input", terms.input_micros), ("output-thinking", terms.output_micros)))
        return _quote(terms, prices, terms.tariff)

    def offer(self):
        _wire(self.request)
        return self._priced(self._read()) if self.source else _quote(None, DOCUMENTED["text"], DOCUMENT)

    def consent(self, quote, cap):
        # Even an authentic mock approval of public arithmetic is insufficient.
        return Approval(quote, cap, self._sign("once", [ATTEMPT, quote.digest, cap]))

    def _check(self, approval, cx=None):
        quote = approval.quote
        expected = self._sign("once", [ATTEMPT, quote.digest, approval.cap])
        if not hmac.compare_digest(approval.signature, expected):
            raise Conflict("Unauthenticated fixture approval.")
        return self._current(quote, cx)

    def _current(self, quote, cx):
        body = _wire(self.request)
        terms = self._read(cx)
        if (quote.digest != self._priced(terms).digest
                or not terms.issued <= int(time.time()) < terms.expires):
            raise QuoteInvalidated("Obtain a fresh offer and approval.")
        return terms, body

    def reserve(self, approval):
        terms, _ = self._check(approval)
        quote = approval.quote
        return self.ledger.reserve(quote, attempt_id=ATTEMPT, approved_cents=quote.ceiling_cents,
                                   run_cap_cents=approval.cap, credential_version=terms.credential,
                                   provider_model=projection.MODEL)

    def _claim(self, approval):
        # Same standalone transition as BudgetLedger.mark_dispatching, with the
        # additional signed-terms check INSIDE the locked transaction. No graph.
        with self.store._budget_guard(), self.store.tx() as cx:
            row = self.ledger._row(cx, ATTEMPT)
            if row["state"] != "prepared" or cx.execute("SELECT 1 FROM fixture_refusal").fetchone():
                return False
            if self.ledger._graph_run(cx, row) is not None or self.ledger._has_plan(cx, row["run_id"]):
                raise Conflict("Not a standalone fixture.")
            quote = approval.quote
            if (row["quote_digest"] != quote.digest or row["quote_json"] != canonical(asdict(quote))
                    or row["request_digest"] != quote.request_digest or row["revision_id"] != quote.revision_id
                    or row["run_id"] != RUN or row["run_cap_cents"] != approval.cap
                    or row["provider_model"] != projection.MODEL or row["disposition"] != "reserved"
                    or row["ceiling"] != quote.ceiling_cents or row["authorized_cents"] != quote.ceiling_cents):
                raise Conflict("The stored reservation does not match this approval.")
            cx.execute("SAVEPOINT authorize")
            try:
                terms, _ = self._check(approval, cx)
                if row["credential_version"] != terms.credential:
                    raise QuoteInvalidated("Credential pin changed.")
                won = self.ledger._commit_intent(cx, row)
                self._check(approval, cx)
                return won
            except QuoteInvalidated:
                cx.execute("ROLLBACK TO authorize")
                cx.execute("INSERT INTO fixture_refusal VALUES (?)", (ATTEMPT,))
                return False

    def _timeout(self, body):
        self.callbacks += 1
        raise TimeoutError("Synthetic missing acknowledgement")

    def simulate(self, approval):
        if not self._claim(approval):
            return "refused"
        # This critical section only invokes a local counter. Never do network
        # I/O under a SQLite lock. The earlier intent is already durable.
        with self.store.tx() as cx:
            try:
                _, body = self._check(approval, cx)
            except Conflict:
                result = "withheld_after_intent"
            else:
                try:
                    self._timeout(body)
                except TimeoutError:
                    result = "synthetic_timeout"
                else:
                    raise AssertionError("Only a simulated timeout is supported")
        self.ledger.record_outcome(ATTEMPT, state="uncertain")
        return result


def main():
    lab = Lab()
    try:
        public = lab.offer()
        try:
            lab.reserve(lab.consent(public, public.ceiling_cents))
        except Conflict:
            if lab.ledger.inspect() or lab.callbacks:
                raise AssertionError("Public-only probe reserved or called")
        else:
            raise AssertionError("Public-only probe admitted")
        lab.install_fiction()
        quote = lab.offer()
        approval = lab.consent(quote, quote.ceiling_cents)
        lab.reserve(approval)
        result = lab.simulate(approval)
        lab.reopen()
        repeated = lab.simulate(approval)
        row = lab.ledger.inspect(ATTEMPT)
        print(canonical({"wire_sha256": WIRE, "public_only": "refused", "invoice_ceiling": None,
                         "fictional_result": result, "reopened": repeated, "mock_callbacks": lab.callbacks,
                         "fictional_held_cents": row["ceiling"], "state": row["state"], "provider_requests": 0}))
    finally:
        lab.tmp.cleanup()


if __name__ == "__main__":
    main()

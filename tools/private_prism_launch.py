"""Private owner launcher. No signer, defaults, web registration, retries or settlement."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import resource
import sqlite3
import sys
import sysconfig
import time

RUNTIME = Path(__file__).resolve().parents[1]
HOME = RUNTIME.parent
ENROLL = HOME / "enrollment"
ACTIVE = HOME / "authority"


def check(ok):
    if not ok:
        raise ValueError("Private launch refused")


def startup():
    check(sys.platform == "linux" and sys.flags.isolated and sys.flags.no_site
          and sys.flags.dont_write_bytecode and len(sys.argv) == 1
          and dict(os.environ) in ({}, {"LC_CTYPE": "C.UTF-8"})
          and len(os.listdir("/proc/self/task")) == 1)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    sys.path[:0] = [str(RUNTIME), sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]


def bundle():
    """Independent verifier must pin this digest from an immutable reviewed build."""
    h = sha256()
    for base in ("cutline", "tools", "tests/fixtures/v3_director"):
        check((RUNTIME / base).resolve(strict=True) == RUNTIME / base)
        for path in sorted((RUNTIME / base).rglob("*")):
            check(not path.is_symlink())
            if not path.is_dir():
                check(path.is_file() and path.suffix != ".pyc")
                h.update(str(path.relative_to(RUNTIME)).encode() + b"\0" + sha256(path.read_bytes()).digest())
    return h.hexdigest()


def private(path):
    from cutline.v3.director_runner import _private
    check(path.is_absolute() and path == path.resolve(strict=True))
    return _private(path.lstat(), directory=True)


def read(path, name, limit=8192):
    from cutline.v3.director_runner import _private, _read
    identity = private(path)
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        check(_private(os.fstat(fd), directory=True) == identity)
        value = _read(fd, name, limit)
        check(private(path) == identity)
        return value
    finally:
        os.close(fd)


def record(path, name, fields):
    from cutline.v3.costing import canonical
    raw = read(path, name + ".json")
    value = json.loads(raw)
    check(type(value) is dict and set(value) == set(fields.split())
          and canonical(value).encode("ascii") == raw)
    return value


def binary(value, size):
    check(type(value) is str and re.fullmatch("[a-f0-9]+", value) and len(value) == 2 * size)
    return bytes.fromhex(value)


def host():
    private(HOME)
    check(RUNTIME.name == "runtime" and not os.path.lexists(ACTIVE / "REVOKED"))
    config = record(ENROLL, "host",
                    "candidate tree runtime instance workspace controls settings receipt reviewer owner "
                    "settings_sha256 receipt_sha256")
    for field in ("candidate", "tree"):
        binary(config[field], 20)
    binary(config["instance"], 32)
    for field in ("settings_sha256", "receipt_sha256"):
        binary(config[field], 32)
    check(binary(config["owner"], 32) != binary(config["reviewer"], 32))
    paths = [Path(config[k]) for k in ("workspace", "controls", "settings", "receipt")]
    for path in paths:
        private(path)
        check(not path.is_relative_to(HOME) and not HOME.is_relative_to(path))
    check(all(not a.is_relative_to(b) for i, a in enumerate(paths) for j, b in enumerate(paths) if i != j))
    return config


class _JournalReader:
    """Read existing state without running the application's installation or migration paths."""
    account_budget = None

    def __init__(self, workspace):
        self.root = workspace

    @contextmanager
    def tx(self, write):
        from cutline import budget_contract
        check(write is False)
        db = self.root / "studio.sqlite3"
        check(db.is_file() and db.resolve(strict=True) == db)
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)) as cx:
            cx.row_factory = sqlite3.Row
            cx.execute("PRAGMA query_only=ON")
            cx.execute("BEGIN")
            budget_contract.validate(cx, self.root)
            yield cx


def journal(workspace, *, read_only=False):
    from cutline.db import Store
    from cutline.workspaces import Workspaces
    from cutline.v3.store import V3Store
    from cutline.v3.execution import TrustedScope
    from cutline.v3.director_journal import DirectorJournal
    scope = TrustedScope("owner", "default")
    if read_only:
        return DirectorJournal(V3Store(_JournalReader(workspace), scope, initialize=False), initialize=False)
    store = Store(workspace, require_existing=True, allow_legacy_key=False)
    Workspaces(store)
    return DirectorJournal(V3Store(store, scope))


def reconstruct(config, offer, *, read_only=False, estimate_exception=False):
    """Derive authority inputs; no authority issued here. No plaintext or vault access."""
    from cutline.v3.costing import Charge, Tariff, Quote, DIRECTOR_NAMESPACE, digest
    from cutline.v3.director import ModelRequest
    from cutline.v3.director_attempt import DirectorApproval
    from cutline.v3.director_runner import LaunchPin
    from cutline.v3.provider_adapters import INTERACTIONS, TransportRequest
    from cutline.v3.provider_http import request_fingerprint
    from tools.v3_prism_quote import _EXCLUDED, _wire, prism

    binary(offer["terms_sha256"], 32)
    service = journal(Path(config["workspace"]), read_only=read_only)
    view = service.view(offer["job"], include_evidence=True)
    # A prior build's offline draft may still have identical request bytes.
    # Do not authorize it unless the current Director policy accepts the draft.
    # This runs in the read-only describe/preflight path, before the launch lease.
    check(view["scope"] == service.store.scope.to_dict()
          and view["state"] == "valid_draft"
          and view["response_source"] == "offline_import"
          and view["response_provenance"] == "caller_supplied"
          and view["provider_dispatch_authorized"] is False
          and len(view["attempts"]) == 1)
    saved = view["attempts"][0]
    body = _wire(ModelRequest(**saved["intent"]["request"]))
    request = TransportRequest("POST", INTERACTIONS, prism.HEADERS, body.decode(),
                               offer["version"], offer["project"], 60, 524288)
    # The attested maximum is not an expected cost or a public tariff.
    # Pin the evidence pack, absolute vault locations and runtime into the signed terms.
    if estimate_exception:
        # This amount is the local accounting hold, never an invoice bound.
        kind = "owner-test-estimated-cost-local-reserve"
        microusd = offer["approved_cents"] * 10000
        schema = "cutline.private.prism.estimate-exception.v1"
    else:
        kind = "qualified-all-in"
        microusd = offer["invoice_max_microusd"]
        schema = "cutline.private.prism.v1"
    terms = digest({"schema": schema, "host": config, "offer": offer})
    tariff = Tariff(kind, terms, "planning_text", microusd,
                    evidence_ref="sha256:" + offer["terms_sha256"])
    quote = Quote("owner/default", DIRECTOR_NAMESPACE + offer["job"], saved["intent_sha256"],
                  request_fingerprint(request, service.store.scope), kind + ":" + terms,
                  (Charge("planning-bound", "planning", tariff, 0, None, 1),), _EXCLUDED,
                  offer["issued"], offer["expires"])
    approval = DirectorApproval(config["candidate"], config["tree"], offer["nonce"],
                                terms, offer["approved_cents"], quote)
    pin = LaunchPin(service.store.legacy.root, Path(config["controls"]), config["instance"],
                    approval.fingerprint, approval.nonce_sha256, quote.request_digest)
    return pin, service, request, approval


def main():
    startup()
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cutline.v3.director_runner import LaunchPin, instance_digest
    from cutline.v3.costing import canonical
    from cutline.v3.director_sender import _check_slots
    from cutline.v3.director_attempt import DirectorAttempt
    from cutline.v3.director_https import send_once, SenderInputs, CurrentEvidence, _proof

    config = host()
    check(bundle() == config["runtime"])

    def slot():
        return record(ACTIVE, "launch", "approval nonce request deadline_ns")

    launch = slot()
    pin = LaunchPin(Path(config["workspace"]), Path(config["controls"]), config["instance"],
                    launch["approval"], launch["nonce"], launch["request"])
    deadline = launch["deadline_ns"]
    reviewer, owner = (binary(config[k], 32) for k in ("reviewer", "owner"))
    parent = os.getpid()

    def load():
        # Only the supervised child may inspect the scope, terms, database and vaults.
        def offer_now():
            return record(ACTIVE, "offer", "job project version nonce issued expires terms_sha256 "
                          "invoice_max_microusd approved_cents project_available_cents")

        def evidence_now():
            item = record(ACTIVE, "proof", "review account owner")
            return CurrentEvidence(*(binary(item[k], 64) for k in ("review", "account", "owner")),
                                   offer["invoice_max_microusd"], offer["project_available_cents"])

        offer = offer_now()
        check(type(offer["project_available_cents"]) is int)
        evidence = evidence_now()
        check(os.getppid() == parent and host() == config and slot() == launch
              and instance_digest(pin.workspace, pin.controls) == pin.instance_sha256)
        derived, service, request, approval = reconstruct(config, offer)
        check(derived == pin and deadline - time.monotonic_ns() <
              (approval.quote.expires_at - time.time()) * 1_000_000_000)
        job = offer["job"]

        def current(cx):
            check(cx.in_transaction and os.getppid() == parent and os.getsid(0) == os.getpid()
                  and host() == config and canonical(slot()) == canonical(launch)
                  and canonical(offer_now()) == canonical(offer)
                  and evidence_now() == evidence and 0 < deadline - time.monotonic_ns() <= 60_000_000_000)
            # This is a fresh single-purpose Settings account, not a production ledger.
            for table in ("runs", "v3_runs", "budget_records", "cutline_account_provider_versions"):
                check(not cx.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone())
            check(cx.execute("SELECT count(*) FROM cutline_provider_versions").fetchone()[0] == 1
                  and cx.execute("SELECT count(*) FROM owner_workspaces").fetchone()[0] == 1
                  and cx.execute("SELECT count(*) FROM v3_director_jobs").fetchone()[0] == 1
                  and not cx.execute("SELECT 1 FROM v3_spend_reservations WHERE attempt_id!=? LIMIT 1",
                                     (attempt.attempt_id,)).fetchone())
            fd = os.open(pin.controls, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
            try:
                _check_slots(fd, pin)
            finally:
                os.close(fd)
            return evidence

        # Verify the same signed messages the stock sender verifies again before opening.
        public = SenderInputs(service, job, request, approval, current, b"", b"")
        keys = [Ed25519PublicKey.from_public_bytes(k) for k in (reviewer, owner)]

        def approved(cx):
            _proof(cx, pin, public, deadline, *keys)
            return approval

        attempt = DirectorAttempt(service, job, request, approval, current_approval=approved)
        with attempt._guard(), service.store.tx() as cx:
            attempt._current(cx)
            check(not cx.execute("SELECT 1 FROM v3_spend_reservations LIMIT 1").fetchone())
        settings = read(Path(config["settings"]), "settings.fernet", 44)
        receipt = read(Path(config["receipt"]), "receipt.aes", 32)
        import base64
        check(sha256(settings).hexdigest() == config["settings_sha256"] and
              sha256(receipt).hexdigest() == config["receipt_sha256"] and
              len(settings) == 44 and len(receipt) == 32 and
              len(base64.urlsafe_b64decode(settings)) == 32 and base64.urlsafe_b64decode(settings) != receipt)
        attempt.reserve()
        return SenderInputs(service, job, request, approval, current, settings, receipt)

    return send_once(pin, load=load, reviewer_key=reviewer, owner_key=owner, deadline_ns=deadline)


if __name__ == "__main__":
    try:
        result = main()
    except BaseException:
        result = "refused"
    print(result)
    sys.exit(0 if result == "receipt-held" else 1)

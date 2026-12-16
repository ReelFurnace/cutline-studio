"""Durable, self-provisioned offline settlement exercise. No live configuration.

The OS owner and its private authority directory are trusted. The independent
ledger snapshot may be stale; replacing the authority directory too is outside
the guarantee. Never point this tool at an application workspace.
"""
from contextlib import contextmanager
from dataclasses import asdict, replace
import fcntl
import json
import os
from pathlib import Path
import secrets
import re
import stat
from tempfile import mkdtemp
import time

from cutline.db import Conflict, Store
from cutline.v3.costing import BudgetLedger, Charge, CATEGORIES, Quote, Tariff, digest
from cutline.v3.offline_settlement import FixtureEvidence, FixtureObservation, OfflineSettlement

PREFIX = "cutline-offline-authority-"
SCOPE = "offline-fixture/default"
ATTEMPT = "fixture:durable-attempt"


def _private(path, directory=False):
    meta = path.lstat()
    shape = stat.S_ISDIR if directory else stat.S_ISREG
    if (not shape(meta.st_mode) or meta.st_uid != os.geteuid() or meta.st_mode & 0o077
            or (not directory and meta.st_nlink != 1)):
        raise Conflict("The isolated authority is unavailable or not private.")


def _read(path):
    _private(path)
    with path.open("rb") as stream:
        raw = stream.read(32_769)
    if len(raw) > 32_768:
        raise Conflict("The isolated authority record is outside its allowed size.")
    try:
        obj = json.loads(raw)
    except (UnicodeError, ValueError) as error:
        raise Conflict("The isolated authority record is unreadable.") from error
    if type(obj) is not dict:
        raise Conflict("The isolated authority record is invalid.")
    return obj


def _write(root, name, value):
    dest = root / (".new-" + secrets.token_hex(16))
    fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, sort_keys=True, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(dest, root / name)
    dfd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _snapshot(ledger):
    # Include audit evidence and account hold state, not just the row version.
    with ledger.store.tx(False) as cx:
        own = ledger._row(cx, ATTEMPT)
        tables = {}
        for table in ("v3_spend_reservations", "v3_spend_events", "v3_spend_evidence",
                      "v3_spend_holds", "all_exposure"):
            rows = tuple(tuple(r) for r in cx.execute("SELECT * FROM " + table + " LIMIT 1001"))
            if len(rows) > 1000:
                raise Conflict("The isolated history is outside its bounded review size.")
            tables[table] = sorted(rows, key=digest)
    return digest((own, tables))


def provision(*, observe_untracked=False):
    root = Path(mkdtemp(prefix=PREFIX, dir="/tmp"))
    authority, data = root / "authority", root / "ledger"
    authority.mkdir(mode=0o700)
    data.mkdir(mode=0o700)
    (authority / "lock").touch(mode=0o600, exist_ok=False)
    fixture = BudgetLedger(Store(data), SCOPE)
    now = int(time.time())
    key = secrets.token_hex(32)
    q = Quote(SCOPE, "isolated-fixture-" + secrets.token_hex(16), "fixture-revision",
              secrets.token_hex(32), "synthetic-registry",
              (Charge("item", "video", Tariff("synthetic", "v1", "operation", 700000,
                                             evidence_ref="fixture:trusted"), 1, 1, 1),),
              tuple((n, "Not part of the generated fixture operation.") for n in sorted(CATEGORIES - {"video"})),
              now, now+300)
    fixture.reserve(q, attempt_id=ATTEMPT, approved_cents=70, run_cap_cents=80,
                    credential_version="fixture-pin", provider_model="fixture-motion")
    fixture.mark_dispatching(ATTEMPT)
    fixture.record_outcome(ATTEMPT, state="uncertain", receipt_ref="fixture:" + secrets.token_hex(16))
    with fixture.store.tx(False) as cx:
        binding = OfflineSettlement.binding(fixture._row(cx, ATTEMPT))
    charge = FixtureEvidence("fixture-known-charge", binding, "confirmed_charge", 42, now,
                             "The independent synthetic receipt records 42 cents.")
    evidence = [asdict(charge)]
    observation = None
    if observe_untracked:
        # Independent synthetic source: scope anchored to known fixture account,
        # with no mutable attempt for the separate provider-side observation.
        observed_receipt = "fixture:untracked-" + secrets.token_hex(16)
        with fixture.store.tx(False) as cx:
            if cx.execute("SELECT 1 FROM v3_spend_reservations WHERE receipt_ref=?", (observed_receipt,)).fetchone():
                raise Conflict("Synthetic observation unexpectedly matched an existing attempt.")
        observation = FixtureObservation(SCOPE,"untracked_receipt",digest(observed_receipt))
        wrong = replace(charge, evidence_id="fixture-untracked-observation", kind="discrepancy_hold",
                        amount_cents=0, billing_at=None, observation=observation,
                        reason="Verified untracked synthetic operation; hold this account.")
        evidence.append(asdict(wrong))
    _write(authority, "identity.json", {"format": "cutline.fixture.authority.v1", "scope": SCOPE,
          "actor": "fixture-local-operator", "uid": os.geteuid(), "key": key,
          "evidence": evidence, "observed_untracked": asdict(observation) if observation else None})
    # The root is not advertised and the external marker cannot authorize a
    # purchase until the newly observed synthetic conflict is held.
    _write(authority, "checkpoint.json", {"phase": "clean", "fingerprint": _snapshot(fixture),
                                         "observation_applied": False})
    if observe_untracked:
        with open_authority(root, _provisioning=True) as (service, apply, _):
            apply(service.preview(ATTEMPT, "fixture-untracked-observation"))
    return root


@contextmanager
def open_authority(root, *, _provisioning=False):
    root = Path(root)
    if root.parent != Path("/tmp") or not root.name.startswith(PREFIX):
        raise Conflict("Select a disposable directory created by this fixture.")
    authority, data = root / "authority", root / "ledger"
    for path in (root, authority, data):
        _private(path, directory=True)
    lock_path = authority / "lock"
    _private(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as err:
        os.close(fd)
        raise Conflict("The isolated operator has another active session.") from err
    with os.fdopen(fd, "r+") as lock:
        identity = _read(authority / "identity.json")
        checkpoint = _read(authority / "checkpoint.json")
        if (identity.get("format") != "cutline.fixture.authority.v1"
                or identity.get("uid") != os.geteuid() or identity.get("scope") != SCOPE
                or identity.get("actor") != "fixture-local-operator"
                or checkpoint.get("phase") != "clean"
                or (identity.get("observed_untracked") and not checkpoint.get("observation_applied") and not _provisioning)):
            raise Conflict("The authority is missing or has a pending decision; preserve the hold.")
        try:
            evidence = tuple(FixtureEvidence(**{**i, "binding": tuple(i["binding"]),
                "observation": FixtureObservation(**i["observation"]) if i["observation"] else None})
                for i in identity["evidence"])
            key = bytes.fromhex(identity["key"])
            observed = identity.get("observed_untracked")
            items = [item for item in evidence if item.kind == "discrepancy_hold"]
            if observed is None:
                if items:
                    raise ValueError("An observation was not independently anchored.")
            elif (len(items) != 1 or not isinstance(observed, dict) or observed.get("scope") != SCOPE
                  or observed.get("kind") != "untracked_receipt"
                  or type(observed.get("digest")) is not str
                  or not re.fullmatch(r"[0-9a-f]{64}",observed["digest"])
                  or items[0].observation is None or asdict(items[0].observation) != observed):
                raise ValueError("The account observation and its bound evidence differ.")
        except (KeyError, TypeError, ValueError) as err:
            raise Conflict("The independent fixture evidence is invalid.") from err
        db = data / "studio.sqlite3"
        info = db.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            raise Conflict("The fixture ledger is unavailable.")
        ledger = BudgetLedger(Store(data, require_existing=True), SCOPE)
        if _snapshot(ledger) != checkpoint.get("fingerprint"):
            raise Conflict("The fixture ledger does not match its external checkpoint; preserve the hold.")
        svc = OfflineSettlement(ledger, actor=identity["actor"], evidence=evidence, preview_key=key)

        def ensure_current():
            if (_read(authority / "identity.json") != identity
                    or _read(authority / "checkpoint.json") != checkpoint
                    or _snapshot(ledger) != checkpoint["fingerprint"]):
                raise Conflict("The isolated checkpoint changed; reopen before proceeding.")

        def admit():
            ensure_current()
            if _provisioning:
                raise Conflict("Provisioning an observation does not permit admissions.")
            # This is the only durable fixture admission entry, sharing the
            # independent lock/checkpoint and entering the actual ledger guard.
            # First enforce the built-in documented-hold rule, before marking
            # intent; an unexpected error after intent never retries.
            with ledger.store._budget_guard(), ledger.store.tx() as cx:
                ledger.store.check_account_budget(cx, 0)
            with ledger.store.tx(False) as cx:
                run = ledger._row(cx, ATTEMPT)["run_id"]
            now = int(time.time())
            request = "fixture:followup-" + secrets.token_hex(8)
            q = Quote(SCOPE, run, "fixture-revision", secrets.token_hex(32), "synthetic-registry",
                      (Charge("next", "video", Tariff("synthetic", "v1", "operation", 110000,
                                                     evidence_ref="fixture:trusted"), 1, 1, 1),),
                      tuple((n, "Outside the synthetic follow-up.") for n in sorted(CATEGORIES-{"video"})),
                      now, now+300)
            with ledger.store._budget_guard(), ledger.store.tx() as cx:
                ledger.store.check_budget(cx, run, 80, 11)
            _write(authority, "checkpoint.json", {"phase": "pending"})
            result = ledger.reserve(q, attempt_id=request, approved_cents=11, run_cap_cents=80,
                                    credential_version="fixture-pin", provider_model="fixture-motion")
            seal()
            return result

        def seal(*, observed=False):
            _write(authority, "checkpoint.json", {"phase": "clean", "fingerprint": _snapshot(ledger),
                    "observation_applied": checkpoint.get("observation_applied", False) or observed})

        def apply(preview):
            ensure_current()
            _write(authority, "checkpoint.json", {"phase": "pending"})
            # Never automatically retry a pending commit. Recovery cannot infer
            # transport or settlement outcomes from missing mutable state.
            result = svc.commit(ATTEMPT, preview["evidence_id"], preview["version"],
                                preview["before_digest"], preview["preview_digest"])
            seal(observed=preview["evidence_id"] == "fixture-untracked-observation")
            return result
        yield svc, apply, admit

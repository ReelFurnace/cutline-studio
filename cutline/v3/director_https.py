"""Unregistered, isolated Director text sender. No authority issuer or CLI.

This process owns the same exclusive launch as the offline operator, NOT an
additional launch. Never pass workspace/request-derived callbacks or keys.
No response from this sender is an accepted plan or a settled invoice.
"""
import base64
import ctypes
from dataclasses import dataclass
from hashlib import sha256
import os
import resource
import signal
import sys
import time
from typing import Callable

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cutline.provider_settings import _validated_key
from .costing import canonical
from .director_attempt import DirectorApproval, DirectorAttempt
from .director_journal import DirectorJournal
from .director_runner import _lease, _publish, _read, _require, _wait, _RETAINED
from .director_sender import _absent, _check_slots, _review_bytes, review_once
from .provider_adapters import INTERACTIONS, TransportRequest
from .provider_http import ControlledHTTPTransport, PinnedCredential, secure_opener


@dataclass(frozen=True, repr=False)
class CurrentEvidence:
    """Local, revocable, independently signed evidence. Not user input."""
    review_signature: bytes
    account_signature: bytes
    owner_signature: bytes
    invoice_max_microusd: int
    project_available_cents: int


@dataclass(frozen=True, repr=False)
class SenderInputs:
    journal: DirectorJournal
    job: str
    request: TransportRequest
    approval: DirectorApproval
    read_current: Callable  # local authenticated state, never an inline signer
    settings_vault_key: bytes  # independent child-only Fernet vault
    receipt_key: bytes  # independent child-only AES-256 vault


def _proof(cx, pin, data, deadline, reviewer, owner):
    request, approval = data.request, data.approval
    row = cx.execute("SELECT ciphertext FROM cutline_provider_versions WHERE id=?",
                     (request.credential_version,)).fetchone()
    _require(row and type(row[0]) is str and row[0])
    ciphertext = row[0].encode("ascii")
    review = _review_bytes(pin, approval, request, sha256(ciphertext).hexdigest(), deadline)
    evidence = data.read_current(cx)
    _require(type(evidence) is CurrentEvidence
             and type(evidence.invoice_max_microusd) is int
             and evidence.invoice_max_microusd == approval.quote.amount("maximum_quantity")
             and type(evidence.project_available_cents) is int
             and approval.approved_cents <= evidence.project_available_cents <= 10**12)
    reviewer.verify(evidence.review_signature, review)
    # Review alone is never a send permit. The account authority must
    # independently certify the sealed Settings version's billing project,
    # the running build/instance, and the full invoice bound including tax.
    account = canonical({
        "schema": "cutline.director.qualified-account.v1",
        "review_sha256": sha256(review).hexdigest(),
        "basis": "enrolled-project:all-in-USD-including-tax:isolated-host",
        "invoice_max_microusd": evidence.invoice_max_microusd,
        "project_available_cents": evidence.project_available_cents,
    }).encode("ascii")
    reviewer.verify(evidence.account_signature, account)
    intent = canonical({
        "schema": "cutline.director.send-once.v1",
        "qualified_account_sha256": sha256(account).hexdigest(),
        "launch_sha256": sha256(pin.binding()).hexdigest(),
        "action": "one-text-post:no-retries",
        "approved_usd_cents": approval.approved_cents,
    }).encode("ascii")
    owner.verify(evidence.owner_signature, intent)
    return intent, ciphertext, evidence.review_signature


def _send(pin, lease, parent, deadline, reviewer_key, owner_key, load):
    directory, _, validate = lease

    def check():
        validate()
        _require(os.getppid() == parent and time.monotonic_ns() < deadline
                 and dict(os.environ) in ({}, {"LC_CTYPE": "C.UTF-8"}))

    check()
    data = load()
    _require(type(data) is SenderInputs and type(data.receipt_key) is bytes and len(data.receipt_key) == 32
             and type(data.settings_vault_key) is bytes and callable(data.read_current)
             and base64.urlsafe_b64decode(data.settings_vault_key) != data.receipt_key)
    journal, job, request, approval = data.journal, data.job, data.request, data.approval
    store = journal.store.legacy
    _require(store.root == pin.workspace and store.workspace_catalog.root is store
             and store.account_budget.root == pin.workspace and store.workspace_id == "default"
             and store.allow_legacy_key is False and approval.fingerprint == pin.approval_sha256
             and approval.nonce_sha256 == pin.nonce_sha256 and approval.quote.request_digest == pin.request_sha256
             and 0 < deadline - time.monotonic_ns() <= request.timeout_seconds * 1_000_000_000
             and deadline - time.monotonic_ns() < (approval.quote.expires_at - time.time()) * 1_000_000_000)
    cipher = AESGCM(data.receipt_key)
    vault = Fernet(data.settings_vault_key)
    reviewer = Ed25519PublicKey.from_public_bytes(reviewer_key)
    owner = Ed25519PublicKey.from_public_bytes(owner_key)
    marker = "sender-review-" + pin.nonce_sha256
    intent_name = "sender-intent-" + pin.nonce_sha256
    receipt_name = "sender-reply-" + pin.nonce_sha256
    for name in (marker, intent_name, receipt_name):
        _absent(directory, name)
        _absent(directory, name + ".pending")
    expected = None

    def observe(cx):
        nonlocal expected
        check()
        proof = _proof(cx, pin, data, deadline, reviewer, owner)
        if expected is None:
            expected = proof
        _require(proof == expected)
        check()
        return proof

    def current(cx):
        observe(cx)
        return approval

    attempt = DirectorAttempt(journal, job, request, approval, current_approval=current)

    def resolve(scope, version, project):
        _require((scope, version, project) == (attempt.scope, request.credential_version, request.provider_account_id))
        with attempt._guard(), journal.store.tx() as cx:
            attempt._held(cx)
            attempt._current(cx)
            secret = vault.decrypt(expected[1]).decode("ascii")
            _validated_key(secret)
            return PinnedCredential(scope, version, project, secret)

    class OnePost:
        @staticmethod
        def open(wire, *, timeout):
            # Reconstruct the committed opening; require a successful review
            # *in this invocation*. A leftover review file cannot authorize.
            _require(review_once(pin, journal, job, request, approval, deadline_ns=deadline,
                                 reviewer_key=reviewer_key, current_signature=lambda cx: observe(cx)[2]) == "matched")
            opener = secure_opener()
            with attempt._guard(), journal.store.tx() as cx:
                _check_slots(directory, pin)
                _require(_read(directory, marker, len(pin.binding())) == pin.binding())
                row = attempt._held(cx, claimed=True, opened=True)
                store.check_budget(cx, row["run_id"], row["run_cap_cents"], 0)
                attempt._current(cx)
                _publish(directory, intent_name, expected[0])
                _require(_read(directory, intent_name, len(expected[0])) == expected[0])
                attempt._current(cx)
            check()
            _require(approval.quote.created_at <= time.time() < approval.quote.expires_at)
            remaining = min(timeout, (deadline - time.monotonic_ns()) / 1_000_000_000)
            _require(remaining > 0)
            return opener.open(wire, timeout=remaining)

    transport = ControlledHTTPTransport(enabled=True, scope=attempt.scope,
                                        credential_resolver=resolve, opener=OnePost())
    response = attempt.exchange(request, transport=transport)
    retained = False
    try:
        check()
        if response.status == 200 and response.final_url == INTERACTIONS and response.body:
            # Quarantine separate from #215 effect slots. A valid GCM tag
            # does NOT authenticate an invoice, response semantics or plan.
            aad = pin.binding() + b"\n" + expected[0] + b"\nquarantine-http-200-json"
            iv = os.urandom(12)
            _publish(directory, receipt_name, iv + cipher.encrypt(iv, response.body, aad))
            packet = _read(directory, receipt_name, request.maximum_bytes + 28)
            _require(cipher.decrypt(packet[:12], packet[12:], aad) == response.body)
            retained = True
    finally:
        _require(attempt.record()["state"] == "uncertain")
    check()
    return retained


def send_once(pin, *, load=None, reviewer_key=None, owner_key=None, deadline_ns=None):
    """Private single-threaded Linux host. Never infer authority from an existing hold.

    Inputs are enrolled out of band. Never retry any result. Use offline
    recover_only after a crash. Even 'receipt-held' retains the full exposure.
    """
    try:
        _require(sys.platform == "linux" and sys.flags.isolated and sys.flags.no_site
                 and sys.flags.dont_write_bytecode and len(sys.argv) == 1
                 and dict(os.environ) in ({}, {"LC_CTYPE": "C.UTF-8"})
                 and len(os.listdir("/proc/self/task")) == 1
                 and signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL
                 and type(deadline_ns) is int and 0 < deadline_ns - time.monotonic_ns() <= 60_000_000_000
                 and callable(load) and type(reviewer_key) is bytes and type(owner_key) is bytes
                 and len(reviewer_key) == len(owner_key) == 32 and reviewer_key != owner_key)
        parent = os.getpid()
        with _lease(pin, False) as lease:
            _require(time.monotonic_ns() < deadline_ns)
            pid = os.fork()
            if pid == 0:
                try:
                    _require(ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) == 0 and os.getppid() == parent)
                    os.setsid()
                    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
                    os.umask(0o077)
                    fd = os.open(os.devnull, os.O_RDWR)
                    for std in range(3):
                        os.dup2(fd, std)
                    for n in map(int, os.listdir("/proc/self/fd")):
                        if n > 2 and n not in lease[:2]:
                            try:
                                os.close(n)
                            except OSError:
                                pass
                    retained = _send(pin, lease, parent, deadline_ns, reviewer_key, owner_key, load)
                    os._exit(_RETAINED if retained else 1)
                finally:
                    os._exit(1)
            result = _wait(pid, deadline_ns)
            return "receipt-held" if result == "retained" else result
    except Exception:
        return "refused"

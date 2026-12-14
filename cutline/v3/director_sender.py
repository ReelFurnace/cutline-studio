"""Private, *non-sending* side of the single-use Director handoff.

No transport, key resolution, issuer, registration or recovery path. A trusted
host must independently pin the review authority and supply a revocable,
authenticated LOCAL reader. A match consumes a review slot, not a send permit.
"""
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .costing import canonical
from .director_attempt import DirectorAttempt
from .director_runner import LaunchPin, _private, _publish, _read, _require, instance_digest


def _review_bytes(pin, approval, request, sealed_sha256, deadline_ns):
    """The reviewer must reconstruct this independently, not sign sender input."""
    return canonical({
        "schema": "cutline.director.sender-review-only.v1",
        "launch": sha256(pin.binding()).hexdigest(),
        "candidate": approval.candidate_sha, "tree": approval.tree_sha,
        "scope": approval.quote.scope, "project": request.provider_account_id,
        "settings_version": request.credential_version, "sealed_settings_sha256": sealed_sha256,
        "terms": approval.terms_sha256, "quote": approval.quote.digest,
        "all_in_usd_cents": approval.approved_cents, "request_limit": 1,
        "boot": Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip(),
        "monotonic_deadline_ns": deadline_ns,
    }).encode("ascii")


def _check_slots(directory, pin):
    binding = pin.binding()
    _require(instance_digest(pin.workspace, pin.controls) == pin.instance_sha256
             and _private(os.fstat(directory), directory=True) == _private(pin.controls.lstat(), directory=True))
    # The review must be concurrent with a supervised lease. Contention
    # alone cannot identify its owner: the independent reader must also
    # attest this is the approved launch, not recovery or restore.
    fd = os.open("admission.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        _require(_private(os.fstat(fd)) == _private((pin.controls / "admission.lock").lstat()))
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise ValueError("No active lease.")
    finally:
        os.close(fd)
    for name in ("request-" + pin.request_sha256, "nonce-" + pin.nonce_sha256):
        _require(_read(directory, name, len(binding)) == binding)
        _absent(directory, name + ".pending")
    for suffix in ("", ".pending"):
        _absent(directory, "effect-" + pin.nonce_sha256 + suffix)


def _absent(directory, name):
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise ValueError("Occupied Director slot.")


def review_once(pin, journal, job, request, approval, *, deadline_ns, reviewer_key, current_signature):
    """Check an already-opened attempt once during its supervised launch.

    'matched' is an offline observation only. The issuer must withdraw the
    current signature on cancellation, dead host, or terms/enrollment drift.
    The deadline is inherited from the original launch, never renewed here.
    All outcomes retain the full hold. No call, settlement or retry follows.
    """
    try:
        _require(type(pin) is LaunchPin and type(deadline_ns) is int
                 and type(reviewer_key) is bytes and callable(current_signature))
        pin.binding()
        key = Ed25519PublicKey.from_public_bytes(reviewer_key)
        _require(approval.fingerprint == pin.approval_sha256 and approval.nonce_sha256 == pin.nonce_sha256
                 and approval.quote.request_digest == pin.request_sha256)
        store = journal.store.legacy
        _require(store.root == pin.workspace and store.workspace_catalog.root is store
                 and store.account_budget.root == pin.workspace and store.workspace_id == "default"
                 and store.allow_legacy_key is False)
        marker = "sender-review-" + pin.nonce_sha256
        directory = os.open(pin.controls, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            def current(cx):
                _check_slots(directory, pin)
                row = cx.execute("SELECT ciphertext FROM cutline_provider_versions WHERE id=?",
                                 (request.credential_version,)).fetchone()
                _require(row and type(row[0]) is str and row[0])
                sealed = sha256(row[0].encode("ascii")).hexdigest()
                message = _review_bytes(pin, approval, request, sealed, deadline_ns)
                signature = current_signature(cx)
                _require(type(signature) is bytes and len(signature) == 64)
                key.verify(signature, message)
                _require(0 < deadline_ns - time.monotonic_ns() <= 60_000_000_000)
                return approval

            attempt = DirectorAttempt(journal, job, request, approval, current_approval=current)
            with attempt._guard(), journal.store.tx() as cx:
                _absent(directory, marker)
                _absent(directory, marker + ".pending")
                row = attempt._held(cx, claimed=True, opened=True)
                store.check_budget(cx, row["run_id"], row["run_cap_cents"], 0)
                attempt._current(cx)
                # Never overwrite a previous receipt or consume an uncertain
                # opening twice. Incomplete publication burns this slot too.
                _publish(directory, marker, pin.binding())
                attempt._current(cx)
                _check_slots(directory, pin)
                _require(_read(directory, marker, len(pin.binding())) == pin.binding())
        finally:
            os.close(directory)
        _require(time.monotonic_ns() < deadline_ns
                 and approval.quote.created_at <= time.time() < approval.quote.expires_at)
        return "matched"
    except Exception:
        return "held"

"""External Prism release primitive. Not part of the sender or Studio.

Run each role under independent custody, on the same enrolled Linux boot.
The role service pins its public keys, grant reader, signer and durable slot
directory out of band. Never accept any of those dependencies from a caller.
No CLI, key files, networking, ledger, database, dispatch or recovery here.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from cutline.v3.costing import Charge, DIRECTOR_NAMESPACE, Quote, Tariff, canonical, digest
from cutline.v3.director_attempt import DirectorApproval
from cutline.v3.director_runner import LaunchPin, _private, _publish, _require
from cutline.v3.director_sender import _review_bytes
from cutline.v3.execution import TrustedScope
from cutline.v3.provider_adapters import INTERACTIONS, TransportRequest
from cutline.v3.provider_http import request_fingerprint
from tools.v3_prism_admission import BODY
from tools.v3_prism_quote import _EXCLUDED, _wire, prism


def _json(obj):
    return canonical(obj).encode("ascii")


def _record(raw, names):
    _require(type(raw) is bytes and 0 < len(raw) <= 8192)
    obj = json.loads(raw)
    _require(type(obj) is dict and set(obj) == set(names.split()) and _json(obj) == raw)
    return obj


def _hash(text, size=64):
    _require(type(text) is str and len(text) == size and re.fullmatch("[a-f0-9]+", text)
             and len(set(text)) > 1)


def _verify(key, signature, message):
    _require(type(signature) is bytes and len(signature) == 64)
    Ed25519PublicKey.from_public_bytes(key).verify(signature, message)


@dataclass(frozen=True, repr=False)
class Enrollment:
    """The first two fields come from the service trust store, NOT host.json."""
    reviewer: bytes
    owner: bytes
    host: bytes
    offer: bytes
    sealed_sha256: str
    intent_sha256: str

    def derive(self):
        h = _record(self.host, "candidate tree runtime instance workspace controls settings receipt "
                    "reviewer owner settings_sha256 receipt_sha256")
        o = _record(self.offer, "job project version nonce issued expires terms_sha256 "
                    "invoice_max_microusd approved_cents project_available_cents")
        for key, name in ((self.reviewer, "reviewer"), (self.owner, "owner")):
            _require(type(key) is bytes and len(key) == 32 and key.hex() == h[name])
            _hash(h[name])
        _require(self.owner != self.reviewer)
        for name in ("candidate", "tree"):
            _hash(h[name], 40)
        for item in (self.sealed_sha256, self.intent_sha256, h["runtime"], h["instance"],
                     h["settings_sha256"], h["receipt_sha256"], o["nonce"], o["terms_sha256"]):
            _hash(item)
        paths = [Path(h[k]) for k in ("workspace", "controls", "settings", "receipt")]
        _require(all(p.is_absolute() and ".." not in p.parts for p in paths))
        _require(all(not a.is_relative_to(b) for i, a in enumerate(paths) for j, b in enumerate(paths) if i != j))
        _require(re.fullmatch("director_job_[a-f0-9]{32}", o["job"])
                 and re.fullmatch("[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", o["version"])
                 and re.fullmatch("[a-z][a-z0-9-]{4,28}[a-z0-9]|[1-9][0-9]{5,19}", o["project"]))
        _require(type(o["project_available_cents"]) is int
                 and 1 <= o["approved_cents"] <= o["project_available_cents"] <= 10**12)
        # Rebuild the reviewed bytes from the hand-authored control, never
        # from a launch request. No workspace, ciphertext or vault is read.
        model_request, _ = prism.evaluate(prism.canonical(prism.prism()[1]))
        request = TransportRequest("POST", INTERACTIONS, prism.HEADERS, _wire(model_request).decode(),
                                   o["version"], o["project"], 60, 524288)
        terms = digest({"schema": "cutline.private.prism.v1", "host": h, "offer": o})
        tariff = Tariff("qualified-all-in", terms, "planning_text", o["invoice_max_microusd"],
                        evidence_ref="sha256:" + o["terms_sha256"])
        quote = Quote("owner/default", DIRECTOR_NAMESPACE + o["job"], self.intent_sha256,
                      request_fingerprint(request, TrustedScope("owner", "default")), "qualified-all-in:" + terms,
                      (Charge("planning-bound", "planning", tariff, 0, None, 1),), _EXCLUDED,
                      o["issued"], o["expires"])
        _require(quote.expires_at - quote.created_at <= 600)  # NetworkPermit, not just Quote
        approval = DirectorApproval(h["candidate"], h["tree"], o["nonce"], terms, o["approved_cents"], quote)
        pin = LaunchPin(*paths[:2], h["instance"], approval.fingerprint, o["nonce"], quote.request_digest)
        return _Plan(self, pin, approval, request, o["project_available_cents"])


@dataclass(frozen=True, repr=False)
class _Plan:
    enrollment: Enrollment
    pin: LaunchPin
    approval: DirectorApproval
    request: TransportRequest
    available: int

    def prior(self, role):
        """Canonical durable consent/review, not itself accepted by the sender."""
        _require(role in ("reviewer", "owner"))
        return _json(dict(schema="cutline.prism.prior.v1", role=role,
                          action="qualify-host-and-account" if role == "reviewer" else "one-text-post:no-retries",
                          host=json.loads(self.enrollment.host), offer=json.loads(self.enrollment.offer),
                          launch_sha256=sha256(self.pin.binding()).hexdigest(),
                          boot=Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip(),
                          sealed_sha256=self.enrollment.sealed_sha256, intent_sha256=self.enrollment.intent_sha256,
                          request_sha256=self.pin.request_sha256, body_sha256=BODY,
                          model=prism.MODEL, tier="standard", max_output_tokens=prism.OUTPUT_LIMIT,
                          quota_scope=self.approval.quote.scope, quote_sha256=self.approval.quote.digest,
                          timeout_seconds=60, request_limit=1))

    def window(self, deadline_ns):
        """Public-to-authorities coordination bytes, not authority or a launch record."""
        _require(type(deadline_ns) is int)
        return _json(dict(schema="cutline.prism.window.v1", deadline_ns=deadline_ns,
                          reviewer_sha256=sha256(self.prior("reviewer")).hexdigest(),
                          owner_sha256=sha256(self.prior("owner")).hexdigest()))


def _burn(directory, pin, grant):
    _require(directory == directory.resolve(strict=True))
    identity = _private(directory.lstat(), directory=True)
    fd = os.open(directory, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        _require(_private(os.fstat(fd), directory=True) == identity)
        for prefix, value in (("request-", pin.request_sha256), ("nonce-", pin.nonce_sha256)):
            _publish(fd, prefix + value, sha256(grant).digest())
        _require(_private(directory.lstat(), directory=True) == identity)
    finally:
        os.close(fd)


def _messages(plan, deadline):
    review = _review_bytes(plan.pin, plan.approval, plan.request, plan.enrollment.sealed_sha256, deadline)
    account = _json(dict(schema="cutline.director.qualified-account.v1",
                         review_sha256=sha256(review).hexdigest(),
                         basis="enrolled-project:all-in-USD-including-tax:isolated-host",
                         invoice_max_microusd=plan.approval.quote.amount("maximum_quantity"),
                         project_available_cents=plan.available))
    intent = _json(dict(schema="cutline.director.send-once.v1",
                        qualified_account_sha256=sha256(account).hexdigest(),
                        launch_sha256=sha256(plan.pin.binding()).hexdigest(),
                        action="one-text-post:no-retries", approved_usd_cents=plan.approval.approved_cents))
    return review, account, intent


def release(enrollment, deadline_ns, *, reviewer_prior, owner_prior, current, slots,
            role, sign=None, reviewed=None, consent=None):
    """Call in three distinct processes: reviewer, owner, publisher.

    Recompute every message. Both prior grants and an independently observed
    current window are mandatory. A failed or interrupted issue burns the
    slot; never renew the window. No signing callback on the publisher.
    """
    _require(type(enrollment) is Enrollment and type(deadline_ns) is int)
    plan = enrollment.derive()
    _verify(enrollment.reviewer, reviewer_prior, plan.prior("reviewer"))
    _verify(enrollment.owner, owner_prior, plan.prior("owner"))
    window = plan.window(deadline_ns)

    def check():
        observed = current()
        _require(type(observed) is bytes and observed == window)
        remaining = deadline_ns - time.monotonic_ns()
        quote = plan.approval.quote
        now = time.time_ns()
        _require(0 < remaining <= 60_000_000_000 and quote.created_at * 10**9 <= now
                 and now + remaining < quote.expires_at * 10**9)

    check()
    review, account, intent = _messages(plan, deadline_ns)
    if role == "reviewer":
        _require(callable(sign) and reviewed is None and consent is None)
        _burn(slots, plan.pin, window)
        check()
        first = sign(review)
        _verify(enrollment.reviewer, first, review)
        check()
        second = sign(account)
        _verify(enrollment.reviewer, second, account)
        check()
        return first, second
    _require(type(reviewed) is tuple and len(reviewed) == 2)
    _verify(enrollment.reviewer, reviewed[0], review)
    _verify(enrollment.reviewer, reviewed[1], account)
    if role == "owner":
        _require(callable(sign) and consent is None)
        _burn(slots, plan.pin, window)
        check()
        signature = sign(intent)
        _verify(enrollment.owner, signature, intent)
        check()
        return signature
    _require(role == "publisher" and sign is None)
    _verify(enrollment.owner, consent, intent)
    _burn(slots, plan.pin, window)
    check()
    proof = _json(dict(review=reviewed[0].hex(), account=reviewed[1].hex(), owner=consent.hex()))
    launch = _json(dict(approval=plan.approval.fingerprint, nonce=plan.pin.nonce_sha256,
                        request=plan.pin.request_sha256, deadline_ns=deadline_ns))
    return proof, launch

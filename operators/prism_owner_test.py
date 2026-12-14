"""Uninstalled owner-signed operator for the single isolated S1 Prism test.

This is not the dual-signature sender, a public route, or an issuer. Only a
trusted local operator with a verified tariff can prepare the exact challenge.
"""
import base64
import ctypes
from hashlib import sha256
import os
from pathlib import Path
import re
import resource
import signal
import sys
import sysconfig
import time

RUNTIME = Path(__file__).resolve().parents[1]
INSTALL = RUNTIME.parent
ACTIVE = INSTALL / "owner-test-authority"
ESTIMATE_ACTIVE = INSTALL / "owner-test-estimate-authority"
ENROLL = INSTALL / "owner-test-enrollment"
MAX_TEST_CENTS = 100
_HOST = ("candidate tree runtime operator instance workspace controls settings receipt "
         "owner settings_sha256 receipt_sha256")
_SHARED_OFFER = "job project version nonce issued expires terms_sha256 approved_cents project_available_cents"
_OFFER = _SHARED_OFFER + " invoice_max_microusd"
_ESTIMATE_OFFER = _SHARED_OFFER + " estimate_microusd risk_ack"
_RISK_ACK = "One test POST; actual provider charge may exceed the estimate and local reserve."


def _authority(estimate):
    return ((ESTIMATE_ACTIVE, _ESTIMATE_OFFER, "estimate-evidence.json") if estimate
            else (ACTIVE, _OFFER, "verified-terms.json"))


def runtime_init():
    if not (sys.platform == "linux" and sys.flags.isolated and sys.flags.no_site
            and sys.flags.dont_write_bytecode and len(os.listdir("/proc/self/task")) == 1
            and dict(os.environ) in ({}, {"LC_CTYPE": "C.UTF-8"})
            and signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL):
        raise ValueError("not an isolated operator")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    sys.path[:0] = [str(RUNTIME), sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]


def route_check():
    """External operator must also enforce a Gemini-only TLS egress relay."""
    import socket
    links = {x.split(":")[0].strip() for x in Path("/proc/net/dev").read_text().splitlines()[2:]}
    if links != {"lo"}:
        raise ValueError("unexpected network interface")
    addresses = {x[4][0] for x in socket.getaddrinfo(
        "generativelanguage.googleapis.com", 443, type=socket.SOCK_STREAM)}
    if addresses != {"127.0.0.1"}:
        raise ValueError("missing dedicated TLS relay")


def _boot():
    return Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip()


def _snapshot(*, read_only, estimate=False):
    from tools.private_prism_launch import binary, bundle, check, private, read, record, reconstruct
    from cutline.v3.director_runner import instance_digest
    private(INSTALL)
    active, fields, evidence = _authority(estimate)
    check(RUNTIME.name == "runtime" and not os.path.lexists(active / "REVOKED"))
    config = record(ENROLL, "host", _HOST)
    for field, size in (("candidate", 20), ("tree", 20), ("runtime", 32), ("operator", 32),
                        ("owner", 32), ("settings_sha256", 32), ("receipt_sha256", 32), ("instance", 32)):
        binary(config[field], size)
    paths = tuple(Path(config[key]) for key in ("workspace", "controls", "settings", "receipt"))
    for p in paths:
        private(p)
        check(not p.is_relative_to(INSTALL) and not INSTALL.is_relative_to(p))
    check(all(not a.is_relative_to(b) for i, a in enumerate(paths) for j, b in enumerate(paths) if i != j))
    check(instance_digest(*paths[:2]) == config["instance"])
    offer = record(active, "offer", fields)
    check(isinstance(offer["project"], str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{5,62}", offer["project"]))
    for key in ("issued", "expires", "approved_cents", "project_available_cents"):
        check(type(offer[key]) is int)
    if estimate:
        check(type(offer["estimate_microusd"]) is int
              and 0 < offer["estimate_microusd"] <= MAX_TEST_CENTS * 10000
              and offer["approved_cents"] == MAX_TEST_CENTS
              and offer["risk_ack"] == _RISK_ACK)
    else:
        check(type(offer["invoice_max_microusd"]) is int and 0 < offer["invoice_max_microusd"]
              and offer["approved_cents"] == (offer["invoice_max_microusd"] + 9999) // 10000)
    check(0 < offer["approved_cents"] <= MAX_TEST_CENTS
          and offer["approved_cents"] <= offer["project_available_cents"] <= 10**12
          and 0 < offer["expires"] - offer["issued"] <= 600
          and offer["issued"] <= time.time() < offer["expires"])
    check(sha256(read(active, evidence)).hexdigest() == offer["terms_sha256"])
    check(bundle() == config["runtime"] and sha256(Path(__file__).read_bytes()).hexdigest() == config["operator"])
    window = record(active, "window", "deadline_ns")
    deadline = window["deadline_ns"]
    check(type(deadline) is int and 0 < deadline - time.monotonic_ns() <= 60_000_000_000
          and deadline - time.monotonic_ns() < (offer["expires"] - time.time()) * 1_000_000_000)
    pin, service, request, approval = reconstruct(config, offer, read_only=read_only, estimate_exception=estimate)
    return config, offer, pin, service, request, approval, deadline


def _signed(config, offer, pin, request, approval, deadline, sealed):
    from cutline.v3.costing import canonical
    packet = {
        "schema": "cutline.director.owner-only-supervised-s1.v1",
        "purpose": "S1 test only: one text POST, no retry, no production grant",
        "candidate": config["candidate"], "tree": config["tree"],
        "runtime": config["runtime"], "operator": config["operator"],
        "instance": config["instance"], "boot": _boot(), "monotonic_deadline_ns": deadline,
        "pin": sha256(pin.binding()).hexdigest(), "job": offer["job"],
        "project": offer["project"], "settings_version": request.credential_version,
        "sealed_row_sha256": sha256(sealed).hexdigest(), "quote": approval.quote.digest,
        "terms_sha256": offer["terms_sha256"],
        "authorized_cents": offer["approved_cents"], "available_cents": offer["project_available_cents"],
        "expires": offer["expires"], "request_limit": 1,
    }
    if "estimate_microusd" in offer:
        packet.update(schema="cutline.director.owner-only-estimate-exception.v1",
                      estimate_microusd=offer["estimate_microusd"], invoice_max_verified=False,
                      risk_ack=offer["risk_ack"])
    else:
        packet["all_in_microusd"] = offer["invoice_max_microusd"]
    return canonical(packet).encode("ascii")


def _sealed(cx, version):
    from tools.private_prism_launch import check
    row = cx.execute("SELECT ciphertext FROM cutline_provider_versions WHERE id=?", (version,)).fetchone()
    check(row and isinstance(row[0], str) and row[0])
    return row[0].encode("ascii")


def _decision(snapshot):
    config, offer, pin, service, request, approval, deadline = snapshot
    with service.store.tx(False) as cx:
        return _signed(config, offer, pin, request, approval, deadline,
                       _sealed(cx, request.credential_version))


def _authority_current(config, offer, deadline, signature):
    from tools.private_prism_launch import binary, check, read, record
    active, fields, evidence = _authority("estimate_microusd" in offer)
    check(time.monotonic_ns() < deadline and offer["issued"] <= time.time() < offer["expires"]
          and not os.path.lexists(active / "REVOKED")
          and record(active, "window", "deadline_ns") == {"deadline_ns": deadline}
          and record(ENROLL, "host", _HOST) == config
          and record(active, "offer", fields) == offer
          and binary(record(active, "approval", "signature")["signature"], 64) == signature
          and sha256(read(active, evidence)).hexdigest() == offer["terms_sha256"])


def _preflight(snapshot):
    """Reject unsigned/stale challenges before consuming the one-use launch slot."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from tools.private_prism_launch import binary, record
    config, offer, _, _, _, _, deadline = snapshot
    active, _, _ = _authority("estimate_microusd" in offer)
    signature = binary(record(active, "approval", "signature")["signature"], 64)
    decision = _decision(snapshot)
    Ed25519PublicKey.from_public_bytes(binary(config["owner"], 32)).verify(signature, decision)
    _authority_current(config, offer, deadline, signature)
    return signature, decision


def _send(lease, snapshot, parent, proof):
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cutline.provider_settings import _validated_key
    from cutline.v3.director_attempt import DirectorAttempt
    from cutline.v3.director_runner import _publish, _read
    from cutline.v3.director_sender import _absent, _check_slots
    from cutline.v3.provider_adapters import INTERACTIONS
    from cutline.v3.provider_http import ControlledHTTPTransport, PinnedCredential, secure_opener
    from tools.private_prism_launch import binary, check, read
    config, offer, pin, service, request, approval, deadline = snapshot
    directory, _, validate = lease
    signature, expected_decision = proof
    active, _, _ = _authority("estimate_microusd" in offer)
    _authority_current(config, offer, deadline, signature)
    verifier = Ed25519PublicKey.from_public_bytes(binary(config["owner"], 32))
    intent = "owner-test-intent-" + pin.nonce_sha256
    receipt = "owner-test-reply-" + pin.nonce_sha256
    for file in (intent, receipt):
        _absent(directory, file)
        _absent(directory, file + ".pending")
    settings = read(Path(config["settings"]), "settings.fernet", 44)
    aes = read(Path(config["receipt"]), "receipt.aes", 32)
    check(sha256(settings).hexdigest() == config["settings_sha256"]
          and sha256(aes).hexdigest() == config["receipt_sha256"] and len(aes) == 32
          and len(settings) == 44 and base64.urlsafe_b64decode(settings) != aes)
    vault = Fernet(settings)
    cipher = AESGCM(aes)
    verified = None

    def observe(cx):
        nonlocal verified
        validate()
        _check_slots(directory, pin)
        check(os.getppid() == parent)
        _authority_current(config, offer, deadline, signature)
        for table in ("runs", "v3_runs", "budget_records", "cutline_account_provider_versions"):
            check(not cx.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone())
        check(cx.execute("SELECT count(*) FROM cutline_provider_versions").fetchone()[0] == 1
              and cx.execute("SELECT count(*) FROM owner_workspaces").fetchone()[0] == 1
              and cx.execute("SELECT count(*) FROM v3_director_jobs").fetchone()[0] == 1
              and not cx.execute("SELECT 1 FROM v3_spend_reservations WHERE attempt_id!=? LIMIT 1",
                                 (attempt.attempt_id,)).fetchone())
        sealed = _sealed(cx, request.credential_version)
        decision = _signed(config, offer, pin, request, approval, deadline, sealed)
        verifier.verify(signature, decision)
        check(decision == expected_decision and (verified is None or verified == decision))
        verified = decision
        return sealed

    def current(cx):
        observe(cx)
        return approval

    attempt = DirectorAttempt(service, offer["job"], request, approval, current_approval=current)

    def resolve(scope, version, project):
        check((scope, version, project) == (attempt.scope, request.credential_version, request.provider_account_id))
        with attempt._guard(), service.store.tx() as cx:
            attempt._held(cx)
            secret = vault.decrypt(observe(cx)).decode("ascii")
            _validated_key(secret)
            return PinnedCredential(scope, version, project, secret)

    class OnePost:
        @staticmethod
        def open(wire, *, timeout):
            with attempt._guard(), service.store.tx() as cx:
                row = attempt._held(cx, claimed=True, opened=True)
                attempt.store.check_budget(cx, row["run_id"], row["run_cap_cents"], 0)
                observe(cx)
                _publish(directory, intent, verified)
                check(_read(directory, intent, len(verified)) == verified)
                observe(cx)
            validate()
            remaining = min(timeout, (deadline - time.monotonic_ns()) / 1_000_000_000)
            check(remaining > 0 and time.time() < offer["expires"]
                  and not os.path.lexists(active / "REVOKED"))
            return secure_opener().open(wire, timeout=remaining)

    attempt.reserve()
    response = attempt.exchange(request, transport=ControlledHTTPTransport(
        enabled=True, scope=attempt.scope, credential_resolver=resolve, opener=OnePost()))
    held = False
    try:
        validate()
        if response.status == 200 and response.final_url == INTERACTIONS and response.body:
            aad = pin.binding() + b"\n" + verified + b"\nowner-test-quarantine-http-200-json"
            iv = os.urandom(12)
            _publish(directory, receipt, iv + cipher.encrypt(iv, response.body, aad))
            packet = _read(directory, receipt, request.maximum_bytes + 28)
            check(cipher.decrypt(packet[:12], packet[12:], aad) == response.body)
            held = True
    finally:
        check(attempt.record()["state"] == "uncertain")
    return held


def main():
    from cutline.v3.director_runner import _lease, _RETAINED, _wait
    from tools.private_prism_launch import check
    args = sys.argv[1:]
    check(len(args) == 1 and args[0] in {"describe", "send", "describe-estimate", "send-estimate"})
    estimate = args[0].endswith("-estimate")
    snapshot = _snapshot(read_only=True, estimate=estimate)
    deadline = snapshot[-1]
    pin = snapshot[2]
    if args[0].startswith("describe"):
        sys.stdout.buffer.write(_decision(snapshot))
        return None
    proof = _preflight(snapshot)
    route_check()
    _authority_current(snapshot[0], snapshot[1], deadline, proof[0])
    parent = os.getpid()
    with _lease(pin, False) as lease:
        check(time.monotonic_ns() < deadline)
        pid = os.fork()
        if pid == 0:
            try:
                check(ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) == 0 and os.getppid() == parent)
                os.setsid()
                fd = os.open(os.devnull, os.O_RDWR)
                for standard in range(3):
                    os.dup2(fd, standard)
                for other in map(int, os.listdir("/proc/self/fd")):
                    if other > 2 and other not in lease[:2]:
                        try:
                            os.close(other)
                        except OSError:
                            pass
                # Reopen trust and journal in the child; never reuse parent workspace objects.
                child = _snapshot(read_only=False, estimate=estimate)
                check(child[:3] == snapshot[:3] and child[4:] == snapshot[4:])
                os._exit(_RETAINED if _send(lease, child, parent, proof) else 1)
            finally:
                os._exit(1)
        return "receipt-held" if _wait(pid, deadline) == "retained" else "held"


if __name__ == "__main__":
    try:
        runtime_init()
        outcome = main()
    except Exception:
        outcome = "refused"
    if outcome is not None:
        print(outcome)
    sys.exit(0 if outcome is None or outcome == "receipt-held" else 1)

"""Local-only fake authorities and synthetic urllib peer. No sockets."""
from dataclasses import replace
from email.message import Message
from hashlib import sha256
import fcntl
import io
import sqlite3
import os
from pathlib import Path
import ssl
import sys
import time
from unittest.mock import patch
from urllib.request import HTTPSHandler
from urllib.response import addinfourl

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cutline.v3.costing import canonical
from cutline.v3 import director_https as sender

FAKE_KEY = b"only_injected_offline_token"
SETTINGS_KEY = b"MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="
REPLY = b'{"id":"private-test-only","status":"unverified"}'


def run(pin, load, mark, case, limit):
    def offline(event, args):
        if event.startswith("socket."):
            mark("network-attempt")
            raise AssertionError("Offline")
    sys.addaudithook(offline)
    reviewer = Ed25519PrivateKey.generate()
    owner = Ed25519PrivateKey.generate()
    deadline = time.monotonic_ns() + limit * 1_000_000_000
    digest = sha256(pin.binding()).hexdigest()
    intent_file = pin.controls / ("sender-intent-" + pin.nonce_sha256)

    def private_inputs():
        data = load()
        with data.journal.store.tx() as cx:
            sealed = cx.execute("SELECT ciphertext FROM cutline_provider_versions WHERE id='version-test'").fetchone()[0]
        review = canonical({
            "schema": "cutline.director.sender-review-only.v1", "launch": digest,
            "candidate": "a"*40, "tree": "b"*40, "scope": "owner/default",
            "project": "project-test", "settings_version": "version-test",
            "sealed_settings_sha256": sha256(sealed.encode("ascii")).hexdigest(),
            "terms": "d"*64, "quote": data.approval.quote.digest,
            "all_in_usd_cents": 21, "request_limit": 1,
            "boot": Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip(),
            "monotonic_deadline_ns": deadline,
        }).encode("ascii")
        maximum = 209999 if case == "https-wrong-invoice" else 210000
        available = 20 if case == "https-insufficient" else 21
        account = canonical({
            "schema": "cutline.director.qualified-account.v1",
            "review_sha256": sha256(review).hexdigest(),
            "basis": "enrolled-project:all-in-USD-including-tax:isolated-host",
            "invoice_max_microusd": maximum, "project_available_cents": available,
        }).encode("ascii")
        intent = canonical({
            "schema": "cutline.director.send-once.v1",
            "qualified_account_sha256": sha256(account).hexdigest(),
            "launch_sha256": digest, "action": "one-text-post:no-retries",
            "approved_usd_cents": 21,
        }).encode("ascii")
        evidence = sender.CurrentEvidence(reviewer.sign(review), reviewer.sign(account),
                                          owner.sign(intent), maximum, available)
        if case == "https-review-only":
            evidence = replace(evidence, owner_signature=evidence.review_signature)
        if case == "https-owner-only":
            evidence = replace(evidence, account_signature=evidence.owner_signature)
        if case == "https-other-project":
            evidence = replace(evidence, review_signature=reviewer.sign(review.replace(b"project-test", b"another")))
        if case == "https-bad-seal":
            evidence = replace(evidence, review_signature=reviewer.sign(
                review.replace(sha256(sealed.encode("ascii")).hexdigest().encode(), b"0"*64)))

        def current(cx):
            if not cx.in_transaction or (case == "https-revoke" and intent_file.exists()):
                return None
            return evidence

        vault = Fernet.generate_key() if case == "https-wrong-vault" else SETTINGS_KEY
        return sender.SenderInputs(data.journal, data.job, data.request, data.approval,
                                   current, vault, data.receipt_key)

    def peer(handler, request):
        mark("peer")
        ctx = handler._context
        if not (request.get_method() == "POST" and request.full_url ==
                "https://generativelanguage.googleapis.com/v1beta/interactions"
                and request.get_header("X-goog-api-key") == FAKE_KEY.decode()
                and request.get_header("Api-revision") == "2026-05-20"
                and sha256(request.data).hexdigest() == "481909f1014f99777453314738b09f0a4a9bf3589856a0f4ff2e0395f3839b4a"
                and request.has_proxy() is False and 0 < request.timeout < limit
                and ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname and not ctx.keylog_filename
                and ctx.minimum_version >= ssl.TLSVersion.TLSv1_2
                and intent_file.is_file() and (pin.controls / ("sender-review-" + pin.nonce_sha256)).is_file()):
            raise AssertionError()
        with (pin.workspace / "account-budget.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            db = sqlite3.connect(pin.workspace / "studio.sqlite3", timeout=0)
            try:
                db.execute("BEGIN IMMEDIATE")
                if [r[0] for r in db.execute("SELECT action FROM v3_spend_events ORDER BY id")] != [
                        "reserve", "director_bound", "dispatch", "director_opening"]:
                    raise AssertionError()
            finally:
                db.close()
        mark("checked-peer")
        if case == "https-timeout":
            time.sleep(90)
        if case == "https-lost":
            raise OSError(FAKE_KEY.decode())
        headers = Message()
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(REPLY) + int(case == "https-partial"))
        status = 200
        if case == "https-redirect":
            status = 302
            headers["Location"] = "https://other.invalid/"
        if case == "https-error":
            status = 429
        out = addinfourl(io.BytesIO(REPLY), headers, request.full_url, status)
        out.msg = "Fixture"
        return out

    original = sender._publish

    def publish(directory, name, body):
        original(directory, name, body)
        if (case == "https-postintent" and name.startswith("sender-intent-")
                or case == "https-postcustody" and name.startswith("sender-reply-")):
            os._exit(79)

    with patch.object(HTTPSHandler, "https_open", peer), patch.object(sender, "_publish", publish):
        return sender.send_once(pin, load=private_inputs, deadline_ns=deadline,
                                reviewer_key=reviewer.public_key().public_bytes_raw(),
                                owner_key=(reviewer if case == "https-unqualified" else owner).public_key().public_bytes_raw())

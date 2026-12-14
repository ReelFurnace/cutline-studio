"""Fictional independent signers only. Nothing here is installed on a sender."""
from dataclasses import replace
from hashlib import sha256
import json
import secrets
import time
import unittest
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import test_private_prism_launch as fixture
from cutline.v3.costing import canonical
from operators.prism_issuer import Enrollment, release
from tools.private_prism_launch import reconstruct


class PrismIssuer(unittest.TestCase):
    def setUp(self):
        receiver = self.receiver = fixture.PrivateLaunch()
        self.addCleanup(receiver.doCleanups)
        receiver.setUp()
        for name in ("proof", "launch"):
            (receiver.active / (name + ".json")).unlink()  # discard the original dummy grants
        host = receiver.active.parent / "enrollment" / "host.json"
        offer = receiver.active / "offer.json"
        self.reviewer, self.owner = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
        r, o = [k.public_key().public_bytes_raw() for k in (self.reviewer, self.owner)]
        h = dict(json.loads(host.read_bytes()), reviewer=r.hex(), owner=o.hex(),
                 candidate=secrets.token_hex(20), tree=secrets.token_hex(20))
        v = str(uuid4())
        with receiver.store.tx() as cx:
            sealed = cx.execute("SELECT ciphertext FROM cutline_provider_versions").fetchone()[0]
            cx.execute("INSERT INTO cutline_provider_versions(id,ciphertext) VALUES (?,?)", (v, sealed))
            cx.execute("UPDATE cutline_provider_settings SET key_version=?", (v,))
            cx.execute("DELETE FROM cutline_provider_versions WHERE id='v1'")
        f = dict(json.loads(offer.read_bytes()), version=v, nonce=secrets.token_hex(32),
                 terms_sha256=secrets.token_hex(32))
        fixture.private(host, h)
        fixture.private(offer, f)
        pin, _, _, approval = reconstruct(h, f)
        self.en = Enrollment(r, o, host.read_bytes(), offer.read_bytes(),
                             sha256(sealed.encode()).hexdigest(), approval.quote.revision_id)
        plan = self.en.derive()
        self.assertEqual(plan.pin, pin)
        self.deadline = time.monotonic_ns() + 40_000_000_000
        self.current = plan.window(self.deadline)
        self.kw = dict(reviewer_prior=self.reviewer.sign(plan.prior("reviewer")),
                       owner_prior=self.owner.sign(plan.prior("owner")), current=lambda: self.current)
        self.roles = {}
        for role in ("reviewer", "owner", "publisher"):
            folder = receiver.root.parent / role
            folder.mkdir(mode=0o700)
            self.roles[role] = dict(role=role, slots=folder)
        self.roles["reviewer"]["sign"] = self.reviewer.sign
        self.roles["owner"]["sign"] = self.owner.sign

    def issue(self, role="reviewer", **overrides):
        args = {**self.kw, **self.roles[role], **overrides}
        return release(args.pop("enrollment", self.en), args.pop("deadline_ns", self.deadline), **args)

    def test_exact_grant_runs_unchanged_sender_once(self):
        reviewed = self.issue()
        consent = self.issue("owner", reviewed=reviewed)
        proof, launch = self.issue("publisher", reviewed=reviewed, consent=consent)
        for role, kw in (("reviewer", {}), ("owner", dict(reviewed=reviewed)),
                         ("publisher", dict(reviewed=reviewed, consent=consent))):
            with self.assertRaises(FileExistsError):
                self.issue(role, **kw)
        f = self.receiver
        fixture.private(f.active / "proof.json", proof)
        fixture.private(f.active / "launch.json", launch)
        self.assertEqual(fixture.invoke(f.root, f.script, fake=True), (0, "receipt-held"))
        self.assertEqual(fixture.invoke(f.root, f.script, fake=True), (1, "refused"))
        self.assertEqual((f.root / "observations").read_bytes(), b"1")

    def test_separate_pins_prior_terms_and_deadline(self):
        with self.assertRaises(ValueError):
            self.issue(enrollment=replace(self.en, owner=self.en.reviewer))
        with self.assertRaises(InvalidSignature):
            self.issue(owner_prior=self.kw["reviewer_prior"])
        with self.assertRaises(InvalidSignature):
            self.issue(enrollment=replace(self.en, sealed_sha256=secrets.token_hex(32)))
        with self.assertRaises(InvalidSignature):
            self.issue(enrollment=self.change(invoice_max_microusd=205002))  # still 21 cents
        reviewed = self.issue()
        with self.assertRaises(InvalidSignature):
            self.issue("owner", reviewed=reviewed[::-1])
        later = self.deadline + 1
        self.current = self.en.derive().window(later)
        with self.assertRaises(InvalidSignature):
            self.issue("owner", reviewed=reviewed, deadline_ns=later)
        with self.assertRaises(FileExistsError):
            self.issue(deadline_ns=later)

    def change(self, **values):
        return replace(self.en, offer=canonical(dict(json.loads(self.en.offer), **values)).encode())

    def test_invalid_window_or_placeholder_never_signs(self):
        expires = json.loads(self.en.offer)["issued"] + 601
        for extra in (dict(expires=expires), dict(project_available_cents=20),
                      dict(terms_sha256="0"*64), dict(version="v1")):
            with self.assertRaises(ValueError):
                self.change(**extra).derive()
        for delta in (0, 65):
            self.deadline = time.monotonic_ns() + delta * 10**9
            self.current = self.en.derive().window(self.deadline)
            with self.assertRaises(ValueError):
                self.issue(sign=lambda _: self.fail("outside time window"))

    def test_withdrawal_mid_release_burns_only_authority_slots(self):
        seen = []
        original = self.current

        def withdraw(msg):
            seen.append(True)
            self.current = None
            return self.reviewer.sign(msg)

        with self.assertRaises(ValueError):
            self.issue(sign=withdraw)
        self.assertEqual(seen, [True])
        self.current = original
        with self.assertRaises(FileExistsError):
            self.issue()
        self.assertFalse((self.receiver.active / "launch.json").exists())
        with self.receiver.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)

    def test_withdrawal_before_publish_or_after_signing(self):
        reviewed = self.issue()
        consent = self.issue("owner", reviewed=reviewed)
        with self.assertRaises(InvalidSignature):
            self.issue("publisher", reviewed=reviewed, consent=reviewed[1])
        with self.assertRaises(ValueError):
            self.issue("publisher", reviewed=reviewed, consent=consent, current=lambda: None)
        self.assertFalse((self.receiver.active / "launch.json").exists())

    def test_untrusted_operation_cannot_swap_keys(self):
        with self.assertRaises(InvalidSignature):
            self.issue(sign=self.owner.sign)
        with self.assertRaises(FileExistsError):
            self.issue()

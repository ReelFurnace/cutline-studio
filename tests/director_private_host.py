"""Credential-free host fixture. Application, not this fixture, supervises the attempt."""
import json
import os
from pathlib import Path
import sys
import sysconfig
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE), sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]

from cutline.v3 import director_runner as runner


def main():
    root = Path.cwd()
    if root.name[:3] != "tmp" or (root / "TEST_ONLY").read_bytes() != b"local cutline":
        raise ValueError()
    data = json.loads((root / "test-input").read_bytes())
    mode = data["mode"]
    case = data["case"]
    pin = runner.LaunchPin(root / "workspace", root / "controls", *data["pin"])
    operator = os.getpid()
    limit = data["limit"]

    def mark(name):
        with (root / name).open("ab") as f:
            f.write(b"1")

    def load():
        if os.getppid() != operator or os.getsid(0) != os.getpid():
            raise AssertionError()
        (root / "child").write_text(str(os.getpid()))
        if case == "startup":
            time.sleep(90)
        if case == "socket":
            import socket
            try:
                socket.socket()
            except PermissionError:
                mark("denied")
                raise
            raise AssertionError()
        from cutline.db import Store
        from cutline.workspaces import Workspaces
        from cutline.v3.director_attempt import DirectorApproval
        from cutline.v3.director_journal import DirectorJournal
        from cutline.v3.director import ModelRequest
        from cutline.v3.store import V3Store
        from cutline.v3.execution import TrustedScope, canonical
        from cutline.v3.costing import CATEGORIES, Charge, Quote, Tariff, DIRECTOR_NAMESPACE
        from cutline.v3.provider_adapters import TransportRequest, INTERACTIONS
        from cutline.v3.provider_http import request_fingerprint
        from tools import v3_prism_projection as prism
        from tools.v3_prism_signed_fixture import assess_signed_fixture
        from test_v3_prism_signed_fixture import envelope, wire

        store = Store(root / "workspace", require_existing=True, allow_legacy_key=False)
        Workspaces(store)
        scope = TrustedScope("owner", "default")
        journal = DirectorJournal(V3Store(store, scope))
        job, at = data["job"], data["at"]
        saved = journal.view(job, include_evidence=True)["attempts"][0]
        raw = prism.body_bytes(ModelRequest(**saved["intent"]["request"]))
        req = TransportRequest("POST", INTERACTIONS, prism.HEADERS, raw.decode(), "version-test",
                               "project-test", 10, 524288)
        tariff = Tariff("fiction", "v1", "planning_text", 210000, evidence_ref="test:fiction")
        quote = Quote("owner/default", DIRECTOR_NAMESPACE + job, saved["intent_sha256"],
                      request_fingerprint(req, scope), "fixture", (Charge("text", "planning", tariff, 1, 1, 1),),
                      tuple((c, "Not in fixture") for c in sorted(CATEGORIES - {"planning"})), at, at+300)
        approval = DirectorApproval("a"*40, "b"*40, "c"*64, "d"*64, 21, quote)

        def current(cx):
            mark("approval")
            if mode == "recover" or not cx.in_transaction:
                raise AssertionError()
            if case == "public-prices":
                from dataclasses import replace
                from tools.v3_prism_quote import review
                # Even the rounded public subtotals cannot renew the original
                # fictional hold. A failed approval read returns no authority.
                for candidate, cents in zip(review(journal, job, req), (82, 164), strict=True):
                    try:
                        return replace(approval, quote=candidate, approved_cents=cents)
                    except ValueError:
                        mark("incomplete")
                return None
            return approval

        def verify(body):
            if case == "postcustody":
                os._exit(78)
            if case == "bad-verifier":
                raise RuntimeError("private-adapter-detail")
            mark("checked")
            return (body == wire(envelope(canonical(prism.prism()[1])))
                    and assess_signed_fixture(body)["dispatch_authorized"] is False)

        # Only a local fake encryption key, never an account credential.
        key = b"0"*32 if case == "wrong-vault" else b"1"*32
        return runner.PrivateInputs(journal, job, req, approval, current, key, verify)

    def transport():
        from cutline.v3.provider_http import ControlledHTTPTransport, PinnedCredential
        from cutline.v3.execution import TrustedScope, canonical
        from test_v3_provider_http import Response
        from test_v3_prism_signed_fixture import envelope, wire
        from tools import v3_prism_projection as prism

        mark("transport")
        def resolve(scope, version, account):
            mark("resolved")
            if case == "revoke":
                (pin.controls / "epoch").write_bytes(b"0" * 64)
            return PinnedCredential(scope, version, account, "only_injected_offline_token")

        class Local:
            @staticmethod
            def open(request, *, timeout):
                mark("opens")
                if case == "blocked":
                    time.sleep(90)
                if case == "prectrl":
                    os._exit(79)
                if case == "redirect":
                    return Response(status=302)
                if case == "malformed":
                    return Response(b"{}")
                if case in {"peer", "peer-drift"}:
                    # This mailbox is synthetic IPC only. No URL, request bytes
                    # or credential can be forwarded by the fake peer.
                    from hashlib import sha256
                    from director_fake_peer import publish
                    pin_hash = sha256(pin.binding()).hexdigest()
                    digest = sha256(request.data).hexdigest() if case == "peer" else "0" * 64
                    publish(root, "peer-request", json.dumps({
                        "launch": pin_hash, "method": request.get_method(),
                        "url": request.full_url, "length": len(request.data),
                        "body_sha256": digest,
                    }, sort_keys=True).encode("ascii"))
                    deadline = time.monotonic() + min(timeout, 2.0)
                    proof = root / "peer-response-proof"
                    while not proof.exists():
                        if time.monotonic() >= deadline:
                            raise TimeoutError()
                        time.sleep(0.01)
                    with (root / "peer-response").open("rb") as stream:
                        body = stream.read(524289)
                    if not 0 < len(body) <= 524288 or proof.read_bytes() != (
                            pin_hash + "\n" + sha256(body).hexdigest()).encode("ascii"):
                        raise ValueError("fixture response mismatch")
                    return Response(body)
                return Response(wire(envelope(canonical(prism.prism()[1]))))

        return ControlledHTTPTransport(enabled=True, scope=TrustedScope("owner", "default"),
                                       credential_resolver=resolve, opener=Local())

    if mode == "launch" and case.startswith("https-"):
        from director_https_fixture import run
        return run(pin, load, mark, case, limit)
    if mode == "recover":
        return runner.recover_only(pin, load=load, limit=limit)
    return runner.run_once(pin, load=load, transport=transport, limit=limit)


if __name__ == "__main__":
    print(main())

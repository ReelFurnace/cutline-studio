"""Test-only second process. No provider credentials, imports or network."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time

REQUEST = "e1a01b6cf9edc7d83039554ba0882c550007710592cac5b470e1d424266ba591"
DESTINATION = "https://generativelanguage.googleapis.com/v1beta/interactions"


def publish(root, name, body):
    scratch = root / (name + ".pending")
    fd = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(body)
    os.link(scratch, root / name)
    scratch.unlink()


def main():
    root = Path.cwd()
    if not root.name.startswith("tmp") or (root / "TEST_ONLY").read_bytes() != b"local cutline":
        raise RuntimeError("fixture only")
    launch = (root / "peer-launch").read_text(encoding="ascii")
    receipt = (root / "peer-fixture-response").read_bytes()
    if not receipt or len(receipt) > 524288:
        raise ValueError("fixture size")
    deadline = time.monotonic() + 15
    while not (root / "peer-request").exists():
        if time.monotonic() >= deadline:
            return 4
        time.sleep(0.01)
    envelope = json.loads((root / "peer-request").read_bytes())
    if envelope != dict(launch=launch, method="POST", url=DESTINATION, length=18521, body_sha256=REQUEST):
        return 3
    publish(root, "peer-observed", b"one exact synthetic request")
    if sys.argv[1] == "drop":
        return 0
    publish(root, "peer-response", receipt)
    publish(root, "peer-response-proof", (launch + "\n" + sha256(receipt).hexdigest()).encode("ascii"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Private public-key ceremony. No key generation, private-key input, purchase or issuer."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import sysconfig

ROLES = ("owner", "reviewer")


def require(ok):
    if not ok:
        raise ValueError("Enrollment refused.")


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")


def ceremony():
    require(sys.platform == "linux" and sys.flags.isolated and sys.flags.no_site
            and sys.flags.dont_write_bytecode and len(sys.argv) == 4)
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]),
                    sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import load_der_public_key, Encoding, PublicFormat
    from cutline.v3.director_runner import _private, _publish, _read

    mode = sys.argv[1]
    require(mode in ("prepare", "verify"))
    os.umask(0o077)
    directory = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _private(os.fstat(directory), directory=True)
        files = {role + ".der" for role in ROLES}
        if mode == "verify":
            files.add("challenge")
            files.update(role + ext for role in ROLES for ext in (".json", ".sig"))
        require(set(os.listdir(directory)) == files)
        keys = {}
        for role, fingerprint in zip(ROLES, sys.argv[2:], strict=True):
            raw = _read(directory, role + ".der", 44)  # only an Ed25519 public SPKI
            require(len(raw) == 44 and sha256(raw).hexdigest() == fingerprint)
            key = load_der_public_key(raw)
            require(isinstance(key, Ed25519PublicKey)
                    and key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo) == raw
                    and len(set(key.public_bytes_raw())) > 1)
            keys[role] = key.public_bytes_raw().hex()
        require(keys["owner"] != keys["reviewer"])
        if mode == "prepare":
            _publish(directory, "challenge", os.urandom(32).hex().encode("ascii"))
        nonce = _read(directory, "challenge", 64).decode("ascii")
        require(re.fullmatch("[a-f0-9]{64}", nonce) and len(set(nonce)) > 1)
        for role in ROLES:
            message = encode(dict(schema="cutline.prism.proof-of-possession.v1",
                                  action="prove-key-only:no-spend:no-send", role=role,
                                  nonce=nonce, keys=keys))
            if mode == "prepare":
                _publish(directory, role + ".json", message)
            else:
                require(_read(directory, role + ".json", 1024) == message)
                signature = _read(directory, role + ".sig", 64)
                Ed25519PublicKey.from_public_bytes(bytes.fromhex(keys[role])).verify(signature, message)
        if mode == "verify":
            # Public inventory ONLY. Never write host.json or an authority record.
            _publish(directory, "pins.json", encode(dict(schema="cutline.prism.public-pair.v1",
                                                         challenge=nonce, keys=keys)))
    finally:
        os.close(directory)


if __name__ == "__main__":
    try:
        ceremony()
    except Exception:
        print("Enrollment refused. Preserve records and inspect offline.")
        sys.exit(1)
    print("Public ceremony only. No trust installed, purchase approved or request sent.")

"""Inert, read-only reader-authority foundation; NOT a wired runtime fence.

No caller, startup hook, mount, image label or execution capability is installed
by this module. The host must supply protected out-of-volume authority and the
reviewed lifecycle owner must call it before constructing any Store. This is a
snapshot check, not a lock or an atomic permission to mutate a database.
"""

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import stat


SCHEMA = "cutline.reader-authority.v1"
FILENAME = "reader-floor.json"
MAX_BYTES = 8192
# Recognized syntax only: this list does NOT qualify an image as a capable reader.
RECOGNIZED_V1_CONTRACTS = frozenset(("cutline.execution.v1", "cutline.timeline.v1",
                                   "cutline.render.v1", "cutline.director-execution.v1",
                                   "cutline.timing-revision.v1"))
_ID = re.compile(r"[a-f0-9]{32}\Z")


class ReaderAuthorityUnavailable(RuntimeError):
    """Integration must propagate as a global hold, not a per-run retry."""
    def __init__(self, code):
        self.code = code
        super().__init__(f"Reader authority unavailable ({code}); keep mutation held.")


def _require(condition, code):
    if not condition:
        raise ReaderAuthorityUnavailable(code)


def _contracts(value):
    _require(type(value) is frozenset and bool(value)
             and all(type(item) is str for item in value), "POLICY_INVALID")
    _require(value <= RECOGNIZED_V1_CONTRACTS, "CONTRACT_UNSUPPORTED")
    return value


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_uid, stat.S_IMODE(info.st_mode))


def _file_identity(info):
    return (*_identity(info), info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _trusted_directory(info, owners):
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid in owners
             and not info.st_mode & 0o022, "PATH_UNTRUSTED")


def _open_directory(directory, expected_owner):
    """Walk every component with openat/O_NOFOLLOW; never resolve symlinks.

    Managed default permits only root-owned ancestors. Isolated fixture policy
    additionally permits its explicitly supplied expected owner for ancestors.
    The final authority directory must always have the exact expected owner.
    """
    _require(isinstance(directory, (str, Path)), "POLICY_INVALID")
    path = Path(directory)
    _require(path.is_absolute() and ".." not in path.parts, "PATH_UNTRUSTED")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    fd = os.open("/", flags)
    try:
        _trusted_directory(os.fstat(fd), {0, expected_owner})
        for part in path.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            _trusted_directory(os.fstat(fd), {0, expected_owner})
        info = os.fstat(fd)
        _trusted_directory(info, {expected_owner})
        return path, fd, _identity(info)
    except BaseException:
        os.close(fd)
        raise


def _document(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            _require(key not in result, "DOCUMENT_INVALID")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ReaderAuthorityUnavailable("DOCUMENT_INVALID")

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                           parse_constant=invalid_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise ReaderAuthorityUnavailable("DOCUMENT_INVALID") from None
    _require(type(value) is dict and set(value) ==
             {"schema_version", "authority_id", "generation", "required_contracts"}, "DOCUMENT_INVALID")
    _require(value["schema_version"] == SCHEMA, "CONTRACT_UNSUPPORTED")
    _require(type(value["authority_id"]) is str and _ID.fullmatch(value["authority_id"]), "DOCUMENT_INVALID")
    _require(type(value["generation"]) is int and 1 <= value["generation"] <= 2**63 - 1, "DOCUMENT_INVALID")
    required = value["required_contracts"]
    _require(type(required) is list and 1 <= len(required) <= 16
             and all(type(item) is str for item in required), "DOCUMENT_INVALID")
    _require(len(set(required)) == len(required), "DOCUMENT_INVALID")
    _require(set(required) <= RECOGNIZED_V1_CONTRACTS, "CONTRACT_UNSUPPORTED")
    return value


@dataclass(frozen=True)
class ReaderAuthority:
    authority_id: str
    generation: int
    required_contracts: frozenset[str]
    document_sha256: str
    _directory: Path = field(repr=False)
    _expected_owner: int = field(repr=False)
    _supported_contracts: frozenset[str] = field(repr=False)
    _directory_identity: tuple = field(repr=False)
    _file_identity: tuple = field(repr=False)

    def assert_current(self):
        """Conservative re-read, not permission to write after this call returns.

        Even identical bytes atomically replaced require a new reviewed startup
        token. A stronger generation is not silently adopted mid-process.
        """
        current = inspect_authority(
            self._directory, expected_identity=self.authority_id,
            supported_contracts=self._supported_contracts,
            minimum_contracts=self.required_contracts,
            minimum_generation=self.generation, expected_owner=self._expected_owner,
        )
        _require(current == self, "AUTHORITY_CHANGED")


def inspect_authority(directory, *, expected_identity, supported_contracts,
                      minimum_contracts, minimum_generation=1, expected_owner=0):
    """Read one bounded protected authority snapshot, using only read-only I/O.

    expected_owner defaults to root and is NOT read from environment variables.
    A trusted caller may explicitly set it for isolated non-root fixtures; that
    is not a managed-runtime option. minimum_* and expected_identity come from
    trusted lifecycle policy, never from the document being checked. Supporting
    a known contract here is a caller assertion, not independent image evidence.
    """
    _require(type(expected_owner) is int and 0 <= expected_owner <= 2**32 - 2, "POLICY_INVALID")
    _require(type(minimum_generation) is int and 1 <= minimum_generation <= 2**63 - 1, "POLICY_INVALID")
    _require(type(expected_identity) is str and _ID.fullmatch(expected_identity), "POLICY_INVALID")
    supported = _contracts(supported_contracts)
    minimum = _contracts(minimum_contracts)
    _require(minimum <= supported, "POLICY_INVALID")
    directory_fd = file_fd = None
    try:
        path, directory_fd, directory_identity = _open_directory(directory, expected_owner)
        file_fd = os.open(FILENAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                          dir_fd=directory_fd)
        before = os.fstat(file_fd)
        _require(stat.S_ISREG(before.st_mode) and before.st_uid == expected_owner
                 and not before.st_mode & 0o022 and before.st_nlink == 1, "FILE_UNTRUSTED")
        _require(0 < before.st_size <= MAX_BYTES, "DOCUMENT_INVALID")
        raw = bytearray()
        while len(raw) <= MAX_BYTES:
            chunk = os.read(file_fd, MAX_BYTES + 1 - len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        _require(len(raw) <= MAX_BYTES and len(raw) == before.st_size, "DOCUMENT_INVALID")
        after = os.fstat(file_fd)
        _require(_file_identity(after) == _file_identity(before), "AUTHORITY_CHANGED")
        # Detect ordinary rename/unlink replacement during this bounded read.
        current_file = os.stat(FILENAME, dir_fd=directory_fd, follow_symlinks=False)
        _require(_file_identity(current_file) == _file_identity(before), "AUTHORITY_CHANGED")
        _, reopened_fd, current_directory_identity = _open_directory(path, expected_owner)
        try:
            _require(current_directory_identity == directory_identity, "AUTHORITY_CHANGED")
        finally:
            os.close(reopened_fd)
        value = _document(bytes(raw))
        _require(value["authority_id"] == expected_identity, "IDENTITY_MISMATCH")
        required = frozenset(value["required_contracts"])
        _require(required <= supported, "CONTRACT_UNSUPPORTED")
        _require(value["generation"] >= minimum_generation and minimum <= required, "AUTHORITY_WEAKENED")
        return ReaderAuthority(value["authority_id"], value["generation"], required,
                               hashlib.sha256(raw).hexdigest(), path, expected_owner, supported,
                               directory_identity, _file_identity(before))
    except ReaderAuthorityUnavailable:
        raise
    except (OSError, ValueError, TypeError):
        raise ReaderAuthorityUnavailable("AUTHORITY_UNAVAILABLE") from None
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)

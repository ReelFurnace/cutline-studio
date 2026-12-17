"""Private-only gain vault enrollment without changing frozen app admission."""
from contextlib import contextmanager
import fcntl
import os
import stat

from ..admission import AuthorityUnavailable, TABLES, UNAVAILABLE
from ..db import Conflict, Store
from .assets import AssetStore


_MARKER = ".private-gain-vault.v1"
_PROOF = b"cutline.private-offline-gain-vault.v1 "
_REFUSE = "Private gain admission requires a dedicated workspace without installed app authority."


@contextmanager
def private_gain_admission_file_guard(root):
    """Take the same physical flock as the frozen AdmissionIndex guard.

    The guard is called outside SQLite and is intentionally non-reentrant.
    It cannot initialize or change any ordinary admission record or marker.
    """
    fd = None
    try:
        fd = os.open(root / "admission.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Invalid admission lock")
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        if fd is not None:
            os.close(fd)
        raise AuthorityUnavailable(UNAVAILABLE) from None
    try:
        yield
    finally:
        os.close(fd)


def require_gain_legacy_layout(legacy):
    if (type(legacy) is not Store or legacy.db != legacy.root / "studio.sqlite3"
            or legacy.allow_legacy_key is not False or legacy.account_budget is not None
            or legacy.workspace_catalog is not None or legacy.workspace_id != "default"):
        raise Conflict(_REFUSE)


def _require_main_file(cx, root):
    paths = [row[2] for row in cx.execute("PRAGMA database_list") if row[1] == "main"]
    if paths != [str(root / "studio.sqlite3")]:
        raise Conflict(_REFUSE)


def _refuse_app_authority(cx, root):
    names = {row[0] for row in cx.execute("SELECT name FROM main.sqlite_schema WHERE name IN "
             "('admission_authority','admission_slots','admission_requests','admission_events')")}
    if os.path.lexists(root / "admission-authority.id") or names & TABLES:
        raise Conflict(_REFUSE)


def _wanted(root):
    try:
        directory = root.stat(follow_symlinks=False)
        database = (root / "studio.sqlite3").stat(follow_symlinks=False)
        if (root.resolve(strict=True) != root or not stat.S_ISDIR(directory.st_mode)
                or not stat.S_ISREG(database.st_mode) or directory.st_uid != os.geteuid()
                or database.st_uid != directory.st_uid or directory.st_mode & 0o077
                or database.st_mode & 0o022):
            raise OSError("Unexpected private vault root or database")
        return _PROOF + ("%d:%d:%d:%d\n" %
                         (directory.st_dev, directory.st_ino, database.st_dev, database.st_ino)).encode("ascii")
    except OSError:
        raise Conflict(_REFUSE) from None


def _check_marker(root, expected):
    try:
        fd = os.open(root / _MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as marker:
            meta = os.fstat(marker.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_uid != os.geteuid()
                    or stat.S_IMODE(meta.st_mode) != 0o600 or meta.st_size != len(expected)
                    or marker.read(len(expected) + 1) != expected):
                raise OSError("Invalid vault enrollment marker")
    except OSError:
        raise Conflict(_REFUSE) from None


def require_separate_gain_vault(cx, root):
    """Check installed authority first; require the existing physical vault pin."""
    _require_main_file(cx, root)
    _refuse_app_authority(cx, root)
    _check_marker(root, _wanted(root))


def enroll_private_gain_vault(legacy):
    """Explicitly mark an existing standalone local owner/default media vault.

    Run only in the dedicated vault. This is not app migration or a backup
    restore command. A partial marker always requires separate inspection.
    Never mount this private root as an app or older-version state directory.
    """
    require_gain_legacy_layout(legacy)
    root = legacy.root

    def preflight():
        expected = _wanted(root)
        with legacy.tx(False) as cx:
            _require_main_file(cx, root)
            _refuse_app_authority(cx, root)
            if not cx.execute("SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name='v3_workspace'").fetchone():
                raise Conflict(_REFUSE)
            saved = cx.execute("SELECT account_id,workspace_id,schema_version FROM v3_workspace WHERE singleton=1").fetchone()
            if saved is None or tuple(saved) != ("owner", "default", 1):
                raise Conflict(_REFUSE)
        return expected

    # Installed app DBs fail an initial read-only check before any lock/write.
    expected = preflight()
    with private_gain_admission_file_guard(root):
        if preflight() != expected:
            raise Conflict(_REFUSE)
        path = root / _MARKER
        if os.path.lexists(path):
            _check_marker(root, expected)
            return
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "wb") as marker:
                os.fchmod(marker.fileno(), 0o600)
                marker.write(expected)
                marker.flush()
                os.fsync(marker.fileno())
            folder = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        except OSError:
            raise Conflict(_REFUSE) from None
        _check_marker(root, expected)


def existing_private_gain_directory(root, name):
    """Resolve an already-created Vault directory without any mkdir calls."""
    if name not in ("assets", "work") or root.resolve() != root:
        raise Conflict(_REFUSE)
    parent = root / "v3"
    directory = parent / name
    if (parent.is_symlink() or directory.is_symlink() or not directory.is_dir()
            or directory.resolve(strict=True) != directory):
        raise Conflict(_REFUSE)
    return directory


def existing_private_gain_assets(store):
    """Read-only constructor for the immutable exact AssetStore class.

    Historical compatible readers pin assets.py, including its mkdir-style
    constructor. Initialize the three canonical fields without that constructor
    only after validating an exact, existing V3 workspace and asset directory.
    """
    from .store import V3Store

    if type(store) is not V3Store:
        raise Conflict(_REFUSE)
    with store.tx(False) as cx:
        require_separate_gain_vault(cx, store.root)
        directory = existing_private_gain_directory(store.root, "assets")
    assets = object.__new__(AssetStore)
    assets.store, assets.root, assets.directory = store, store.root, directory
    return assets

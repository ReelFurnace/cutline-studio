"""Linux QA only: stopped fixture's dedicated media tree, never its live SQLite directory.

The collector owns one trusted O_DIRECTORY fd throughout both captures and obtains
quiescence externally (no worker, external writer or writable mount). Repeated scans
detect observed instability; they do not establish quiescence. No paths are skipped.
This is evidence about persistent regular-file content, not host/worker authority.
"""

import contextlib
import hashlib
import os
import re
import stat
from dataclasses import dataclass


class Hold(ValueError):
    """Snapshot or evidence comparison was incomplete; no pass is possible."""


def need(condition):
    if not condition:
        raise Hold("incomplete or mismatched stopped media evidence")


# Intentionally narrow fixture envelope; never silently truncate or exclude.
MAX_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 512
_COMPONENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,119}\Z")


def parts(path):
    need(type(path) is str)
    out = path.split("/")
    need(1 <= len(out) <= 10 and all(_COMPONENT.fullmatch(x) for x in out))
    return tuple(out)


def mount(fd):
    # st_dev alone cannot distinguish a same-device bind mount.
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as src:
        ids = [int(l.split()[1]) for l in src if l.startswith("mnt_id:")]
    need(len(ids) == 1)
    return ids[0]


def ident(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid)


def stamps(s):
    return (s.st_mtime_ns, s.st_ctime_ns)


@dataclass(frozen=True)
class Item:
    identity: tuple
    stamps: tuple
    size: int = 0
    digest: str = ""


@dataclass(frozen=True)
class Snapshot:
    mount_id: int
    items: tuple


@contextlib.contextmanager
def opened(*args, **kwargs):
    fd = os.open(*args, **kwargs)
    try:
        yield fd
    finally:
        os.close(fd)


def _scan(root):
    entries = {}
    total = 0
    mount_id = mount(root)

    def walk(fd, key):
        nonlocal total
        start = os.fstat(fd)
        need(stat.S_ISDIR(start.st_mode) and mount(fd) == mount_id)
        entries[key] = Item(ident(start), stamps(start))
        # Fresh directory file description rather than advancing caller's offset.
        with opened(".", os.O_DIRECTORY | os.O_RDONLY, dir_fd=fd) as reader:
            with os.scandir(reader) as listing:
                for entry in listing:
                    name = entry.name
                    rel = key + (name,)
                    need(len(entries) < MAX_ENTRIES and len(rel) <= 10
                         and _COMPONENT.fullmatch(name) and rel not in entries)
                    # O_PATH prevents opening a swapped device, FIFO or symlink target.
                    with opened(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd) as obj:
                        s = os.fstat(obj)
                        need(mount(obj) == mount_id and s.st_dev == start.st_dev)
                        if stat.S_ISDIR(s.st_mode):
                            walk(obj, rel)
                        else:
                            need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and
                                 0 <= s.st_size <= MAX_BYTES - total)
                            total += s.st_size
                            h = hashlib.sha256()
                            # Reopen the already classified inode, never the entry name.
                            with opened(f"/proc/self/fd/{obj}", os.O_RDONLY | os.O_NONBLOCK) as data:
                                need(ident(os.fstat(data)) == ident(s))
                                left = s.st_size
                                while left:
                                    chunk = os.read(data, min(left, 65536))
                                    need(chunk)
                                    h.update(chunk)
                                    left -= len(chunk)
                                need(not os.read(data, 1))
                            entries[rel] = Item(ident(s), stamps(s), s.st_size, h.hexdigest())
                        last = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        need(ident(last) == ident(s) and stamps(last) == stamps(s)
                             and last.st_nlink == s.st_nlink)
        need(stamps(os.fstat(fd)) == stamps(start))

    walk(root, ())
    return Snapshot(mount_id, tuple(sorted(entries.items())))


def capture(volume_media_fd):
    first = _scan(volume_media_fd)
    need(_scan(volume_media_fd) == first)
    return first


def require_only_canary(before, after, *, workspace, expected_path, size, sha256):
    """Trusted host preselects exact canary location, content and workspace, not app evidence."""
    need(type(size) is int and 0 < size <= MAX_BYTES and type(sha256) is str
         and re.fullmatch(r"[0-9a-f]{64}", sha256))
    scope, canary = parts(workspace), parts(expected_path)
    need(canary[:-1] == scope and before.mount_id == after.mount_id)
    old, new = dict(before.items), dict(after.items)
    need(scope in old and stat.S_ISDIR(old[scope].identity[2]) and canary not in old
         and new.keys() == old.keys() | {canary} and any(item.digest for item in old.values()))
    for key, item in old.items():
        if key == scope:
            # Its directory entry list necessarily changed; inode/mode/owner may not.
            need(new[key].identity == item.identity)
        else:
            need(new[key] == item)
    candidate = new[canary]
    need(stat.S_ISREG(candidate.identity[2]) and candidate.size == size and candidate.digest == sha256)

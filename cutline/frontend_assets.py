"""Read only the reviewed, single-entry plan-inspector build contract.

This is not a directory server. The production Vite build has one JavaScript
entry and one CSS file, with no source maps, dynamic chunks or external URLs.
Unknown manifest structures hold the new inspector without altering old pages.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat


PREFIX = "/plan-inspector-assets/"
ENTRY = "src/main.tsx"
_JS = re.compile(r"assets/plan-inspector-[A-Za-z0-9_-]{8,64}\.js\Z")
_CSS = re.compile(r"assets/plan-inspector-[A-Za-z0-9_-]{8,64}\.css\Z")


class BuildUnavailable(ValueError):
    pass


def _invalid():
    raise BuildUnavailable("The read-only inspector build is unavailable or incompatible. The original plan review remains available.")


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            _invalid()
        value[key] = item
    return value


def _read(root, relative, maximum):
    """Descriptor-relative, bounded reads never follow a link or block on FIFO."""
    descriptors = []
    try:
        flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
        directory = os.open(root, flags | os.O_DIRECTORY)
        descriptors.append(directory)
        components = relative.split("/")
        for component in components[:-1]:
            directory = os.open(component, flags | os.O_DIRECTORY, dir_fd=directory)
            descriptors.append(directory)
        fd = os.open(components[-1], flags, dir_fd=directory)
        descriptors.append(fd)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or not 0 < before.st_size <= maximum:
            _invalid()
        chunks, size = [], 0
        while size <= maximum:
            chunk = os.read(fd, min(65536, maximum + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        after = os.fstat(fd)
        if size != before.st_size or size > maximum or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            _invalid()
        return b"".join(chunks)
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


@dataclass(frozen=True)
class InspectorBuild:
    script: str
    stylesheet: str
    javascript: bytes
    css: bytes
    manifest: bytes

    @classmethod
    def open(cls, root: Path):
        try:
            encoded_manifest = _read(root, ".vite/manifest.json", 16384)
            manifest = json.loads(encoded_manifest.decode("utf-8"),
                                  object_pairs_hook=_unique, parse_constant=lambda _: _invalid())
            if type(manifest) is not dict or set(manifest) != {ENTRY}:
                _invalid()
            entry = manifest[ENTRY]
            if (type(entry) is not dict or set(entry) != {"file", "name", "src", "isEntry", "css"}
                    or entry["name"] != "main" or entry["src"] != ENTRY or entry["isEntry"] is not True
                    or type(entry["file"]) is not str or not _JS.fullmatch(entry["file"])
                    or type(entry["css"]) is not list or len(entry["css"]) != 1
                    or type(entry["css"][0]) is not str or not _CSS.fullmatch(entry["css"][0])):
                _invalid()
            script, stylesheet = entry["file"], entry["css"][0]
            return cls(script, stylesheet, _read(root, script, 1024 * 1024), _read(root, stylesheet, 65536), encoded_manifest)
        except (OSError, ValueError, UnicodeError, RecursionError, TypeError, KeyError):
            _invalid()

    def tags(self):
        # Paths are closed regex matches from the checked build, never a URL
        # supplied by a request, an imported source or the manifest in general.
        return ('<link rel="stylesheet" href="' + PREFIX + self.stylesheet + '">'
                '<script type="module" src="' + PREFIX + self.script + '"></script>')

    def asset(self, path):
        if path == PREFIX + self.script:
            return self.javascript, "text/javascript; charset=utf-8"
        if path == PREFIX + self.stylesheet:
            return self.css, "text/css; charset=utf-8"
        return None


def known_path_shape(path):
    return path.startswith(PREFIX) and bool(_JS.fullmatch(path[len(PREFIX):]) or _CSS.fullmatch(path[len(PREFIX):]))

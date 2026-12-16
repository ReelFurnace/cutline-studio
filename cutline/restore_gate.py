"""Deny-only service fence. Offline reconciliation is not release approval."""
import os
from pathlib import Path


VOLUME_MARKER = ".cutline-restore-v1"
HOST_EPOCH = "restore-epoch-v1"
HOLD = ("Restored data is held. Do not start the API or worker, roll back, or retry purchases. "
        "Preserve the snapshot and receipts for reviewed offline forward repair.")


def restore_held(root):
    """Do not parse a marker as permission, including empty or broken links.

    The root-owned deployment helper independently checks the external epoch.
    Its directory is not mounted inside an ordinary container. Live services
    must be stopped before any restore; this is not a hot-reload protocol.
    """
    try:
        folder = Path(root).resolve()
        paths = []
        while True:
            paths.extend((folder / VOLUME_MARKER, folder / "RESTORE_HOLD.json",
                          folder.parent / "RESTORE_HOLD.json"))
            if folder.parent.name not in ("owner-workspaces", "members"):
                break
            folder = folder.parent.parent
        lock = os.getenv("CUTLINE_ADMISSION_LOCK")
        if lock:
            paths.append(Path(lock).resolve().parent / HOST_EPOCH)
        for path in paths:
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            return True
    except (OSError, RuntimeError):
        return True
    return False

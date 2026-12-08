"""Local visual evidence for the next Gemini shot; never generates a still."""
import hashlib
import json
import os
import uuid

from . import media

REFERENCE_CENTS = 1  # Per bounded JPEG input, separate from output-second allowance.
MAX_JPEG_BYTES = 512_000



def private_deployment():
    return not any(os.environ.get(key) == "1" for key in (
        "CUTLINE_REQUIRE_EXISTING_DATA", "CUTLINE_PUBLIC_SIGNUP", "CUTLINE_PUBLIC_LIVE"))


def pilot_allowed(run_id):
    """One named run in an isolated non-public deployment; off by default."""
    if not private_deployment():
        return False
    target = os.environ.get("CUTLINE_REFERENCE_PILOT_RUN", "")
    try:
        parsed = uuid.UUID(target)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == target == run_id


def sources(shot, manifest):
    previous = manifest[shot["beat"] - 2]
    first = manifest[0]
    return (
        (first, (first["frames"] - 1) // 2),
        (previous, previous["frames"] - 1),
    )


def jpeg(path):
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_JPEG_BYTES + 1)
    except OSError:
        data = b""
    if not 4 < len(data) <= MAX_JPEG_BYTES or not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise media.MediaError("A saved continuity frame is missing or invalid. No new shot was purchased.")
    return data


def prepare(store, run_id, directory, shot, manifest):
    """Store the exact image digests before the paid dispatch is recorded."""
    if not pilot_allowed(run_id):
        raise media.MediaError("Unsent reference-guided shots require this run to be selected in the private test deployment.")
    images, digests = [], []
    pinned = shot.get("reference_digests")
    for source, frame in sources(shot, manifest):
        output = directory / f"continuity-{source['beat']}-{frame}.jpg"
        if pinned is None and not output.is_file():
            def extract(candidate):
                media.continuity_frame(candidate, directory / f"shot-{source['beat']}.mp4", source, frame)
                jpeg(candidate)
            media.atomic(output, extract)
        data = jpeg(output)
        images.append(data)
        digests.append(hashlib.sha256(data).hexdigest())
    if pinned is not None and digests != pinned:
        raise media.MediaError("A saved continuity frame changed. No new shot was purchased.")
    if pinned is None:
        shot["reference_digests"] = digests
        with store.tx() as cx:
            cx.execute("UPDATE runs SET manifest=? WHERE id=?", (json.dumps(manifest), run_id))
    return {**shot, "reference_images": images}

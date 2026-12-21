#!/usr/bin/python3
"""Allow only approved neutral, synthetic MP4/VTT postimages to leave QA scratch."""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import textwrap


NAMES = tuple(f"case-{number:02}{ext}" for number in (1, 2, 3) for ext in (".mp4", ".vtt"))
CAP = {".mp4": 16 * 1024 * 1024, ".vtt": 256 * 1024}
INDEX_CAP = 4096
SUM_CAP = 52 * 1024 * 1024
PINNED_FIXTURE = "d5796290283d8e87f66a7ef3ed8124df95d6dc7da8ccb7df82a4ec25df747bd4"


def need(condition):
    if not condition:
        raise ValueError("QA92_VALIDATION_UNAVAILABLE")


def sealed(directory, name, cap):
    need(type(name) is str and "/" not in name and name not in (".", ".."))
    base = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=base)
        with os.fdopen(fd, "rb") as stream:
            a = os.fstat(stream.fileno())
            need(stat.S_ISREG(a.st_mode) and a.st_nlink == 1 and 0 < a.st_size <= cap)
            data = stream.read(cap + 1)
            b = os.fstat(stream.fileno())
            c = os.stat(name, dir_fd=base, follow_symlinks=False)
            key = lambda x: (x.st_dev, x.st_ino, x.st_mode, x.st_nlink, x.st_size, x.st_mtime_ns, x.st_ctime_ns)
            need(len(data) == a.st_size and key(a) == key(b) == key(c))
            return data
    finally:
        os.close(base)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def exact_records(payload):
    def no_duplicates(items):
        out = dict(items)
        need(len(out) == len(items))
        return out
    rows = json.loads(payload, object_pairs_hook=no_duplicates)
    need(type(rows) is list and len(rows) == len(NAMES))
    ready = {}
    for row in rows:
        need(type(row) is dict and set(row) == {"name", "bytes", "sha256"})
        name, count, digest = row["name"], row["bytes"], row["sha256"]
        need(type(name) is str and name in NAMES and name not in ready
             and type(count) is int and 0 < count <= CAP[Path(name).suffix]
             and type(digest) is str and re.fullmatch("[a-f0-9]{64}", digest))
        ready[name] = (count, digest)
    need(set(ready) == set(NAMES) and sum(v[0] for v in ready.values()) <= SUM_CAP)
    return ready


def boxes(buf, begin, end):
    while begin < end:
        need(end - begin >= 8)
        n, tag = struct.unpack_from(">I4s", buf, begin)
        need(8 <= n <= end - begin)
        yield tag, begin + 8, begin + n
        begin += n
    need(begin == end)


_ALLOWED = {
    b".": {b"ftyp", b"moov", b"free", b"mdat"},
    b"moov": {b"mvhd", b"trak", b"udta"},
    b"trak": {b"tkhd", b"edts", b"mdia"},
    b"edts": {b"elst"},
    b"mdia": {b"mdhd", b"hdlr", b"minf"},
    b"minf": {b"vmhd", b"smhd", b"dinf", b"stbl"},
    b"dinf": {b"dref"},
    b"stbl": {b"stsd", b"stts", b"stss", b"ctts", b"stsc", b"stsz", b"stco", b"co64", b"sgpd", b"sbgp", b"sdtp"},
    b"udta": {b"meta"},
    b"meta": {b"hdlr", b"ilst"},
    b"ilst": {b"\xa9too"},
    b"\xa9too": {b"data"},
}


def stock_atoms(data):
    top = list(boxes(data, 0, len(data)))
    tags = [k for k, _, _ in top]
    need(tags.count(b"ftyp") == tags.count(b"moov") == tags.count(b"mdat") == 1 and tags[0] == b"ftyp")
    visited = 0
    codecs = []
    def visit(container, start, end, depth):
        nonlocal visited
        need(depth <= 12)
        for tag, lo, hi in boxes(data, start, end):
            visited += 1
            need(visited <= 256 and tag in _ALLOWED[container])
            if tag in _ALLOWED:
                step = 4 if tag == b"meta" else 0
                need(not step or data[lo:lo + step] == bytes(step))
                visit(tag, lo + step, hi, depth + 1)
            elif tag == b"free":
                need(hi - lo <= 32 and not any(data[lo:hi]))
            elif tag == b"dref":
                need(data[lo:lo + 8] == bytes(7) + b"\x01")
                child, = boxes(data, lo + 8, hi)
                need(child[0] == b"url " and data[child[1]:child[2]] == bytes(3) + b"\x01")
            elif tag == b"stsd":
                need(data[lo:lo + 8] == bytes(7) + b"\x01")
                codec, low, upper = next(iter(boxes(data, lo + 8, hi)))
                need(upper == hi and codec in {b"avc1", b"mp4a"})
                codecs.append(codec)
                offset = 78 if codec == b"avc1" else 28
                need(upper - low > offset and data[low:low + 8] == bytes(7) + b"\x01")
                if codec == b"mp4a":
                    need(data[low + 8:low + 10] == bytes(2))
                children = {entry for entry, _, _ in boxes(data, low + offset, upper)}
                need(children <= ({b"avcC", b"pasp", b"btrt", b"colr", b"clap"} if codec == b"avc1" else
                                  {b"esds", b"btrt", b"chan"}))
                need((b"avcC" if codec == b"avc1" else b"esds") in children)
            elif tag == b"data":
                need(container == b"\xa9too" and hi - lo <= 80 and data[lo:lo + 8] == b"\x00\x00\x00\x01\x00\x00\x00\x00"
                     and re.fullmatch(rb"Lavf[0-9]+(?:\.[0-9]+){2}", data[lo + 8:hi]))
    visit(b".", 0, len(data), 0)
    need(sorted(codecs) == [b"avc1", b"mp4a"])


def inspect_metadata(blob_path):
    # Only in the network-isolated disposable namespace after worker exit.
    # Never forward FFprobe stderr or its input path, tag text or stream data.
    cmd = ["/usr/bin/prlimit", "--as=1073741824", "--cpu=16", "--nofile=64", "--", "/usr/bin/ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
           "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
           "-show_streams", "-show_format", "-show_chapters", "-show_programs", "-of", "json", str(blob_path)]
    p = subprocess.run(cmd, cwd="/scratch", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, timeout=15, check=True)
    need(0 < len(p.stdout) <= 32768)
    v = json.loads(p.stdout)
    need(not v.get("chapters") and not v.get("programs"))
    video, audio = v["streams"]
    need((video["codec_type"], video["codec_name"], video["width"], video["height"], video["r_frame_rate"],
          video["nb_frames"], video["pix_fmt"], video.get("start_pts")) == ("video","h264",720,1280,"30/1","720","yuv420p",0))
    need((audio["codec_type"],audio["codec_name"],audio["sample_rate"],audio["channels"],audio["time_base"],
          audio.get("start_pts")) == ("audio","aac","48000",2,"1/48000",0))
    for stream, handler in ((video, "VideoHandler"), (audio, "SoundHandler")):
        need(not stream.get("side_data_list") and not stream.get("disposition", {}).get("attached_pic"))
        for k, value in stream.get("tags", {}).items():
            need(type(value) is str and (
                (k == "language" and value == "und") or (k == "handler_name" and value == handler)
                or (k == "vendor_id" and value == "[0][0][0][0]")
                or (k == "encoder" and re.fullmatch(r"Lavc[0-9.]+ libx264", value))))
    for k, value in v["format"].get("tags", {}).items():
        need(type(value) is str and (
            (k == "major_brand" and value in {"isom","mp41","mp42"}) or (k == "minor_version" and value.isdigit())
            or (k == "compatible_brands" and re.fullmatch(r"(?:isom|iso2|avc1|mp41|mp42){1,8}",value))
            or (k == "encoder" and re.fullmatch(r"Lavf[0-9]+(?:\.[0-9]+){2}",value))))
    need(23.99 <= float(v["format"]["duration"]) <= 24.05)


def allowed_vtt():
    fixture = Path("/src/tests/test_v3_factual_reader_fixture.py").read_bytes()
    need(sha(fixture) == PINNED_FIXTURE)
    tree = ast.parse(fixture)
    text, = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
             and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "_TRUE"]
    body = "\n".join(textwrap.wrap(text, width=42, break_long_words=False, break_on_hyphens=False))
    need(re.fullmatch("[A-Za-z .-]+(?:\n[A-Za-z .-]+)?", body) is not None)
    return ("WEBVTT\n\nNOTE Precision: utterance windows; caption status: measured_utterance_windows; no word alignment.\n\n"
            "voice_placement_cue_0\n00:00:00.000 --> 00:00:04.000\n" + body + "\n\n").encode("ascii")


def write_exclusive(directory, name, data):
    fd = os.open(directory / name, os.O_WRONLY | os.O_NOFOLLOW | os.O_EXCL | os.O_CREAT, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def validate_inside():
    root = Path("/scratch")
    staging = root / "neutral-stage"
    ready = exact_records(sealed(root, "neutral-internal-index.json", INDEX_CAP))
    need({x.name for x in staging.iterdir()} == set(NAMES))
    vtt = allowed_vtt()
    output = root / "neutral-safe"
    output.mkdir(mode=0o700)
    for name in NAMES:
        blob = sealed(staging, name, CAP[Path(name).suffix])
        need((len(blob), sha(blob)) == ready[name])
        if name.endswith(".mp4"):
            stock_atoms(blob)
            inspect_metadata(staging / name)
            need(sha(sealed(staging, name, CAP[".mp4"])) == sha(blob))
        else:
            need(blob == vtt)
        write_exclusive(output, name, blob)
    write_exclusive(root, "neutral-approved-index.json", json.dumps(
        [{"name": n,"bytes": ready[n][0],"sha256": ready[n][1]} for n in NAMES], separators=(",",":")).encode())


def export_outside(scratch, output):
    # Host transports only byte-verified allowlisted payload, no decoder.
    checked = exact_records(sealed(scratch, "neutral-approved-index.json", INDEX_CAP))
    source = scratch / "neutral-safe"
    need({x.name for x in source.iterdir()} == set(NAMES))
    output.mkdir(mode=0o700)
    for name in NAMES:
        blob = sealed(source, name, CAP[Path(name).suffix])
        need((len(blob), sha(blob)) == checked[name])
        write_exclusive(output, name, blob)
        need(sha(sealed(output, name, CAP[Path(name).suffix])) == checked[name][1])
    need({x.name for x in output.iterdir()} == set(NAMES))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["inside"]:
            validate_inside()
        elif len(sys.argv) == 4 and sys.argv[1] == "export":
            export_outside(Path(sys.argv[2]), Path(sys.argv[3]))
        else:
            raise ValueError()
    except Exception:
        raise SystemExit("QA92_VALIDATION_UNAVAILABLE") from None

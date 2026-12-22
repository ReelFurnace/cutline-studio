#!/usr/bin/python3
"""One-time neutral synthetic stock Review acquisition. Not a CI test."""
import ast
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import sys
import wave


HEAD = "30703b94767319bcc32671b2eed844549762248f"
TREE = "ba5c647ee9a55ba19b20929a6f7f768ff639a3bb"
SRC, SCRATCH = Path("/src"), Path("/scratch")
VIDEO_CAP = 16 * 1024 * 1024
VTT_CAP = 256 * 1024
PACK_CAP = 52 * 1024 * 1024
_TABLES = ("sqlite_master", "v3_runs", "v3_nodes", "v3_attempts", "v3_assets",
           "v3_review_sessions", "v3_review_evidence", "v3_review_decisions", "budget_records",
           "v3_spend_reservations")
# Input authored literals come from the already-public exact fixture source.
# This file never contains a variant-to-review-alias mapping.
_TRUE = _FALSE = _CLAIM = None
_CROP = (144, 96, 30, 24)
_DIGITS = {"2": frozenset((0, 1, 3, 4, 6)), "4": frozenset((1, 2, 3, 5))}
_SEG = ((13, 6, 26, 7), (40, 14, 7, 18), (40, 39, 7, 18),
        (13, 33, 26, 7), (4, 39, 7, 18), (4, 14, 7, 18), (13, 59, 26, 7))
_MARKER_FRAME = 12
_FIXED_NATIVE_SAMPLES = 64000


_PHASE_EXIT = {
    "CHILD_PREFLIGHT": 41,
    "IMPORTS_AND_STORE": 42,
    "NATIVE_VOICE": 43,
    "OFFLINE_PLAN": 44,
    "ORDINARY_RENDER": 45,
    "REVIEW_ROWS": 46,
    "BOUNDED_SCAN": 47,
    "SEALED_READ": 48,
    "PACK_LIMIT": 49,
    "PACK_COMPARE": 50,
    "WORKER_TIMEOUT": 51,
    "WORKER_TOOL_START": 52,
    "WORKER_TOOL_FAILED": 53,
    "WORKER_STORAGE": 54,
    "WORKER_OUTPUT_LIMIT": 55,
    "WORKER_LOCAL_PROCESSING": 56,
    "WORKER_HELD_UNCLASSIFIED": 57,
    "CURRENT_IDENTITY": 58,
    "PIN_BINDING": 59,
    "MP4_COPY_CAP": 60,
    "MP4_READ": 61,
    "VTT_READ": 62,
    "CASE_RECHECK": 63,
    "BATCH_INVARIANTS": 64,
    "SNAPSHOT_TRANSACTION": 65,
    "STAGE_BYTES": 66,
    "STAGE_INVARIANTS": 67,
}
_PHASE = "CHILD_PREFLIGHT"

def phase(name):
    global _PHASE
    _PHASE = name


def worker_hold_phase(reader, run):
    with reader.store.tx(False, share_reads=True) as cx:
        row = cx.execute("SELECT state,public_error FROM v3_runs WHERE id=?", (run,)).fetchone()
        if row is None or row["state"] != "hold":
            return "WORKER_HELD_UNCLASSIFIED"
        nodes = cx.execute("SELECT kind,reason FROM v3_nodes WHERE run_id=? AND state='failed' LIMIT 2",
                           (run,)).fetchall()
        if len(nodes) != 1 or nodes[0]["kind"] not in {"audio", "video", "render", "verify", "captions", "timeline"}:
            return "WORKER_HELD_UNCLASSIFIED"
        for code, category in (
            ("MEDIA_TIMEOUT", "WORKER_TIMEOUT"),
            ("TOOL_START_FAILED", "WORKER_TOOL_START"),
            ("TOOL_UNAVAILABLE", "WORKER_TOOL_START"),
            ("MEDIA_TOOL_FAILED", "WORKER_TOOL_FAILED"),
            ("MEDIA_DISK_SPACE", "WORKER_STORAGE"),
            ("TEMPORARY_LIMIT", "WORKER_STORAGE"),
            ("TOOL_OUTPUT_LIMIT", "WORKER_OUTPUT_LIMIT"),
            ("LOCAL_PROCESSING_FAILED", "WORKER_LOCAL_PROCESSING"),
        ):
            reason = f"{code}: A local node stopped. Saved inputs were kept; review the issue before resuming."
            if nodes[0]["reason"] == row["public_error"] == reason:
                return category
    return "WORKER_HELD_UNCLASSIFIED"


class Held(Exception):
    pass


def require(ok):
    if not ok:
        raise Held("Private fixture gate did not pass.")


def preflight():
    # Host launcher verifies tar/source tree/digest externally. A CLI marker is
    # not authorization; verify observable physical isolation before app imports.
    require(__debug__ and len(sys.argv) == 4 and sys.argv[1] == HEAD and sys.argv[2] == TREE)
    require(re.fullmatch(r"[1-9][0-9]{0,20}", sys.argv[3]) is not None)
    require(os.stat("/proc/self/ns/net").st_ino != int(sys.argv[3]))
    nets = {line.split(":", 1)[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]}
    require(nets == {"lo"})
    require(len(Path("/proc/net/route").read_text().splitlines()) == 1)
    # Do not inherit socket or credentials from host. Only explicit launcher env.
    require(set(os.environ) <= {"PATH", "LANG", "LC_ALL", "HOME", "TMPDIR"})
    require(os.environ.get("HOME") == "/scratch/home")
    for item in Path("/proc/self/fd").iterdir():
        try:
            dest = os.readlink(item)
        except FileNotFoundError:
            continue
        require(not dest.startswith("socket:"))
    require(SRC.is_dir() and bool(os.statvfs(SRC).f_flag & os.ST_RDONLY))
    require(not (SRC / ".git").exists() and not (SRC / ".env").exists())
    # Full tree and driver are separately verified by the trusted launcher.
    for name, expected in {
        "cutline/v3/review_factual_evidence.py": "3ee97e5fb3b1a3ea04e81afbc40f2f23f4a6dcd42fd8f38b716dc682f78241f6",
        "cutline/v3/review_factual_reader.py": "6965dd6de554da584bbffcf54a1793b3ff38d9c4913a3b14c33cb1a2b2d0a30e",
    }.items():
        source = SRC / name
        require(source.is_file() and not source.is_symlink()
                and sha256(source.read_bytes()).hexdigest() == expected)
    require(Path(__file__).absolute() == Path("/driver/acquire.py")
            and bool(os.statvfs("/driver").f_flag & os.ST_RDONLY))
    root = SCRATCH.lstat()
    require(stat.S_ISDIR(root.st_mode) and root.st_uid == os.getuid()
            and stat.S_IMODE(root.st_mode) == 0o700 and not any(SCRATCH.iterdir()))
    # One private run only; no inherited HOME/source/checkouts; no permission
    # escalation or software install. OS-level launch deadline is independent.
    require(shutil.disk_usage(SCRATCH).free >= 1536 * 1024 * 1024)
    for cmd in ("ffmpeg", "ffprobe", "prlimit"):
        require(shutil.which(cmd, path="/usr/bin:/bin") in ("/usr/bin/" + cmd, "/bin/" + cmd))
    os.umask(0o077)
    (SCRATCH / "home").mkdir(mode=0o700)
    (SCRATCH / "tmp").mkdir(mode=0o700)
    os.environ.update({"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
                       "TMPDIR": "/scratch/tmp", "CUTLINE_V3_OFFLINE": "1",
                       "CUTLINE_V3_DIRECTOR_JOURNAL": "1", "CUTLINE_V3_REVIEW_UI": "1",
                       "CUTLINE_V3_FACTUAL_DIAGNOSTICS": "1", "CUTLINE_ENABLE_LIVE": "0"})
    sys.path.insert(0, str(SRC))


def init_existing_authored_literals():
    global _TRUE, _FALSE, _CLAIM
    data = (SRC / "tests/test_v3_factual_reader_fixture.py").read_bytes()
    require(sha256(data).hexdigest() == "d5796290283d8e87f66a7ef3ed8124df95d6dc7da8ccb7df82a4ec25df747bd4")
    parsed = ast.parse(data)
    selected = {}
    for node in parsed.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            if key in {"_TRUE", "_FALSE", "_CLAIM"}:
                require(key not in selected)
                selected[key] = ast.literal_eval(node.value)
    require(set(selected) == {"_TRUE", "_FALSE", "_CLAIM"} and all(type(v) is str for v in selected.values()))
    _TRUE, _FALSE, _CLAIM = (selected[k] for k in ("_TRUE", "_FALSE", "_CLAIM"))


def _digit_filter(digits):
    w, h, ox, oy = _CROP
    layers = [f"drawbox=x={ox}:y={oy}:w={w}:h={h}:color=black:t=fill"]
    for i, numeral in enumerate(digits):
        for j in sorted(_DIGITS[numeral]):
            x, y, dw, dh = _SEG[j]
            layers.append(f"drawbox=x={ox + x + i * 64}:y={oy + y}:w={dw}:h={dh}:color=white:t=fill")
    return ",".join((*layers, "format=yuv420p"))


def _decode_number(pixels):
    w, h, _, _ = _CROP
    if len(pixels) != w * h:
        raise AssertionError("No exact retained marker crop.")
    decoded = ""
    for i in range(2):
        on = set()
        for j, (x, y, dw, dh) in enumerate(_SEG):
            normal_x = x + i * 64 + dw // 2
            normal_y = y + dh // 2
            level = pixels[normal_y * w + normal_x]
            if level >= 190:
                on.add(j)
            elif level > 45:
                raise AssertionError("Ambiguous rendered marker bars.")
        digit, = [k for k, v in _DIGITS.items() if v == on]
        decoded += digit
    return decoded


def _fixed_voice(native_take, destination):
    # Only privately authored synthetic test data. Never discard speech.
    with wave.open(str(native_take), "rb") as stream:
        assert (stream.getnchannels(), stream.getsampwidth(), stream.getframerate(),
                stream.getcomptype()) == (1, 2, 16000, "NONE")
        samples = stream.getnframes()
        assert 0 < samples < _FIXED_NATIVE_SAMPLES
        pcm = stream.readframes(samples)
    assert len(pcm) == 2 * samples
    with wave.open(str(destination), "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(pcm + bytes(2 * (_FIXED_NATIVE_SAMPLES - samples)))
    measured = probe_audio(destination)
    assert measured["sample_count"] == _FIXED_NATIVE_SAMPLES and measured["nonzero_samples"]
    return measured


def _authored_handlers(digits, native_take, utterance, emission):
    handlers = offline_handlers()
    def visual(context, destination):
        shot = context.node.request["shot"]
        first = shot["id"] == "shot_0"
        require(first or shot["id"] == "shot_1")
        generation = shot["generation"]
        duration, fps, frames = (9, 30, 270) if first else (15, 24, 360)
        require(generation["duration_frames"] == duration * 30
                and (generation["width"], generation["height"]) == (720, 1280)
                and generation["mode"] == "text_to_video"
                and not generation["reference_asset_ids"])
        runner = ToolRunner(cancelled=lambda: context.store.get_run(context.run_id)["cancel_requested"])
        # Simple moving shapes keep both synthetic source shots compressible.
        # The only between-case visual change is still the authored marker.
        background = "0x20384A" if first else "0x253D40"
        tile = "0xFBBF24" if first else "0x73D9B0"
        y = 520 if first else 760
        marker = _digit_filter(digits) if first else "format=yuv420p"
        graph = (f"[0:v][1:v]overlay=x=48+470*abs(sin(n/120)):y={y}:"
                 f"eval=frame:shortest=1,{marker}[v]")
        args = ["-nostdin", "-v", "error", "-n", "-threads", "2", "-filter_threads", "1",
                "-filter_complex_threads", "1", "-f", "lavfi", "-i",
                f"color=c={background}:s=720x1280:r={fps}:d={duration}", "-f", "lavfi", "-i",
                f"color=c={tile}:s=112x96:r={fps}:d={duration}"]
        if not first:
            hue = int(sha256(shot["id"].encode()).hexdigest()[:4], 16) % 360
            args += ["-f", "lavfi", "-i", f"sine=frequency={220 + hue}:sample_rate=48000:duration={duration}"]
        args += ["-filter_complex", graph, "-map", "[v]", "-frames:v", str(frames),
                 "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-crf",
                 "24" if first else "28", "-pix_fmt", "yuv420p"]
        args += ["-an"] if first else ["-map", "2:a:0", "-c:a", "aac", "-b:a", "96k"]
        args += ["-t", str(duration), "-f", "mp4", str(destination)]
        runner.run("ffmpeg", args, cwd=destination.parent, timeout=35)
        output = probe_video(destination, runner=runner)
        require((output["width"], output["height"], output["frame_count"], output["fps_num"], output["fps_den"],
                 output["native_audio_streams"]) == (720, 1280, frames, fps, 1, 0 if first else 1))
        if not first:
            output.update(provenance="synthetic_offline", fixture="moving_flat_shapes", creative_quality="not_evaluated")
        return output

    def audio(context, destination):
        planned = context.node.request
        assert context.node.asset_id == "voice" and planned["audio"]["text"] == _TRUE
        result = _fixed_voice(native_take, destination)
        emission["nascent_source_sha256"] = sha256_file(destination)
        emission["authored_utterance_sha256"] = sha256(utterance.encode()).hexdigest()
        # Deliberate fixture-only injected expected caption/alignment metadata:
        # actual wrong speech must not inherit factual authority from this cue.
        # Both variants present the same bounded intended-caption contract to
        # the ordinary compiler regardless of the private authored WAV inputs.
        result.update(voice=planned["voice"], raw_pcm=True, normalization_applied=False,
            provenance="synthetic_offline", alignment={
                "schema_version": "cutline.alignment.v1",
                "method": "offline-flite-measured-utterances-v1",
                "precision": "utterance_window", "word_precision": False,
                "status": "measured_windows", "transcript_sha256": sha256(_TRUE.encode()).hexdigest(),
                "join_pause_samples": 3200,
                "cues": [{"text": _TRUE, "start_sample": 0, "end_sample": _FIXED_NATIVE_SAMPLES}],
            })
        return result

    return {**handlers, "audio": audio, "video": visual}


def _scan_native_controls(reader, run, session, emission):
    saved = reader.session(run, session)
    binding = saved["binding"]
    assert binding["source_hashes"]["voice"] == emission["nascent_source_sha256"]
    render_pin, caption_pin, timeline_pin = (binding["artifacts"][k]
                                               for k in ("_render", "_captions", "_timeline"))
    render = reader.assets.path(reader.assets.get(render_pin["revision_id"]), verify=True)
    captions = reader.assets.path(reader.assets.get(caption_pin["revision_id"]), verify=True)
    timeline_path = reader.assets.path(reader.assets.get(timeline_pin["revision_id"]), verify=True)
    raw_timeline = timeline_path.read_bytes()
    assert sha256(raw_timeline).hexdigest() == timeline_pin["sha256"]
    timeline = validate_timeline(json.loads(raw_timeline))
    # Physical track IDs/hash pins necessarily differ by render; compare
    # authored plan and measured presentation schedule, not fake identical
    # raw timeline bytes. Exact restricted subset is timing/locus only.
    schedule = {"duration_frames": timeline["duration_frames"], "audio_policy": timeline["audio_policy"],
        "video": [{k: v for k, v in row.items() if k != "asset_revision_id"} for row in timeline["video"]],
        "audio": [{k: v for k, v in row.items() if k != "asset_revision_id"} for row in timeline["audio"]],
        "captions": timeline["captions"]}
    # Private immutable test files only. Raw decode not returned from reader/route.
    assert sha256_file(render) == render_pin["sha256"]
    raw_caption = captions.read_bytes()
    assert sha256(raw_caption).hexdigest() == caption_pin["sha256"]
    flattened = b" ".join(raw_caption.split())
    assert _TRUE.encode() in flattened and _FALSE.encode() not in flattened
    w, h, x, y = _CROP
    common = ["-nostdin", "-v", "error", "-threads", "2", "-filter_threads", "1", "-xerror",
        "-protocol_whitelist", "file,pipe", "-f", "mov", "-enable_drefs", "0",
        "-use_absolute_path", "0", "-i", str(render)]
    runner = ToolRunner()
    pixels = runner.run("ffmpeg", [
        *common, "-map", "0:v:0", "-an", "-vf",
        f"select=eq(n\\,{_MARKER_FRAME}),crop={w}:{h}:{x}:{y},format=gray",
        "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        cwd=render.parent, timeout=35, output_limit=65536)
    # Independently observe motion in each retained shot interval, excluding
    # the marker crop. At 2 fps these interior windows avoid the edit itself.
    motion = runner.run("ffmpeg", [*common, "-map", "0:v:0", "-an", "-vf",
        "crop=720:448:0:450,fps=2,scale=32:16:flags=area,format=gray",
        "-pix_fmt", "gray", "-f", "rawvideo", "-"], cwd=render.parent,
        timeout=35, output_limit=32768)
    cell = 32 * 16
    require(len(motion) == 48 * cell)
    for low, high in ((2, 14), (22, 42)):
        require(len({motion[i * cell:(i + 1) * cell] for i in range(low, high)}) >= 4)
    # The container stream's declared origin is checked independently. This
    # still isn't normal-speed listening or proof from declared metadata alone.
    speech_probe = runner.run("ffprobe", ["-v", "error", "-protocol_whitelist", "file,pipe",
        "-select_streams", "a:0", "-show_entries", "stream=time_base,start_pts,sample_rate,channels",
        "-of", "json", str(render)], cwd=render.parent, timeout=10, output_limit=16384)
    stream, = json.loads(speech_probe)["streams"]
    assert (stream["time_base"], stream["start_pts"], stream["sample_rate"], stream["channels"]) == ("1/48000", 0, "48000", 2)
    # One actual 4-second canonical decoder window. Exact content pinned.
    # Whole playback and perceived words are outside the machine observation.
    last_sample = 4 * 48000
    pcm = runner.run("ffmpeg", [
        *common, "-map", "0:a:0", "-vn", "-af", f"atrim=start_sample=0:end_sample={last_sample}",
        "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", "-f", "s16le", "-"],
        cwd=render.parent, timeout=35, output_limit=786432)
    assert len(pcm) == last_sample * 4 and any(pcm)
    # Strict matched A/B and A/C full decoded stream content. FFmpeg streamhash
    # ignores timestamps, so separate renderer/time-base checks remain required.
    full = runner.run("ffmpeg", [*common, "-map", "0:v:0", "-map", "0:a:0", "-c:v", "rawvideo",
        "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-ac", "2", "-ar", "48000",
        "-f", "streamhash", "-hash", "sha256", "-"], cwd=render.parent, timeout=75, output_limit=4096)
    match = re.fullmatch(rb"0,v,SHA256=([0-9a-f]{64})\n1,a,SHA256=([0-9a-f]{64})\n", full)
    assert match and sha256_file(render) == render_pin["sha256"]
    entire_video, entire_audio = (part.decode("ascii") for part in match.groups())
    return {"actual_marker": _decode_number(pixels), "frame_sha": sha256(pixels).hexdigest(),
            "pcm_sha": sha256(pcm).hexdigest(), "pcm_samples": last_sample,
            "complete_video_sha": entire_video, "complete_audio_sha": entire_audio,
            "caption_sha": caption_pin["sha256"], "schedule_sha": digest_json(schedule),
            "manifest_sha": binding["manifest_sha256"],
            "authored_utterance_sha": emission["authored_utterance_sha256"]}



def snapshots(reader):
    with reader.store.tx(False, share_reads=True) as cx:
        # Tables below are fixed authored identifiers. No data is printed.
        return {t: tuple(map(tuple, cx.execute("SELECT * FROM " + t + " ORDER BY rowid"))) for t in _TABLES}


def render_case(reader, director, label, digits, spoken):
    phase("NATIVE_VOICE")
    raw_voice = SCRATCH / ("voice-" + label + ".wav")
    synthesize_offline(spoken, raw_voice)
    phase("OFFLINE_PLAN")
    manifest = fixture_manifest(2, speech_metadata={"sample_count": _FIXED_NATIVE_SAMPLES, "sample_rate": 16000})
    manifest["audio"][0]["text"] = _TRUE
    brief = {"brief": "Compare one retained marker statement in picture and sound.",
             "genre": "engineering explainer", "audience": "Local validation",
             "factual_mode": "nonfiction", "narration": "english",
             "duration_policy": dict(manifest["duration_policy"]), "required_video_modes": ["text_to_video"]}
    source = {"id": "bench", "title": "Authored calibration note, not factual authority", "text": _TRUE, "url": None}
    context = director.journal.create_context({"request_id": "ctx-" + label, "sources": [source]})
    candidate = {"response_version": "cutline.director.response.v1", "manifest": manifest,
                 "claims": [{"id": _CLAIM, "statement": _TRUE, "basis": "supported_claim",
                              "source_ids": ["bench"], "event_ids": ["event_0"]}]}
    job = director.journal.create_job({"request_id": "job-" + label, "mode": "offline_import", "brief": brief,
         "source_context_revision_id": context["revision_id"], "responses": [canonical(candidate)]})
    require(director.journal.execute(job["job_id"])["state"] == "valid_draft")
    def confirmed(name):
        return {"request_id": name + "-" + label, "confirmed_offline": True}
    plan = director.prepare(job["job_id"], confirmed("plan"))
    run = director.admit(plan["plan_id"], confirmed("admit"))["id"]
    emitted = {}
    phase("ORDINARY_RENDER")
    Worker(reader.store, handlers=_authored_handlers(digits, raw_voice, spoken, emitted)).run_until_idle(run, max_ticks=32)
    if reader.store.get_run(run)["state"] != "review":
        phase(worker_hold_phase(reader, run))
        raise Held()
    phase("REVIEW_ROWS")
    session = reader.create_session(run, {"request_id": "inspect-" + label})["session_id"]
    return run, session, emitted, label


def capture(reader, director, run, session):
    def current(with_media):
        phase("SNAPSHOT_TRANSACTION")
        with reader.store.tx(False, share_reads=True) as cx:
            phase("CURRENT_IDENTITY" if with_media else "CASE_RECHECK")
            identity = _identity_and_current(reader, director, run, session, cx)
            if with_media:
                phase("PIN_BINDING")
            _, binding = _review_record(reader, cx, run, session)
            pins = binding["artifacts"]
            immutable = {k: dict(pins[k]) for k in ("_render", "_captions", "_timeline", "_verification")}
            require(identity[2] == (_CLAIM,) and immutable["_render"]["sha256"] == identity[1].render_sha256
                    and immutable["_captions"]["sha256"] == identity[1].caption_sha256
                    and immutable["_timeline"]["sha256"] == identity[1].timeline_sha256)
            result = (identity, immutable)
            if with_media:
                phase("MP4_COPY_CAP")
                size = immutable["_render"]["size_bytes"]
                require(type(size) is int and 0 < size <= VIDEO_CAP)
                consumed = []
                for logical, cap, kind in (("_render", VIDEO_CAP, "video"), ("_captions", VTT_CAP, "captions")):
                    phase("MP4_READ" if logical == "_render" else "VTT_READ")
                    pin = immutable[logical]
                    asset = reader.assets.get(pin["revision_id"])
                    require(asset.kind == kind and asset.asset_id == logical and asset.provenance == "synthetic_offline"
                            and asset.sha256 == pin["sha256"] and asset.size_bytes == pin["size_bytes"])
                    data = read_sealed_bytes(reader.assets, asset, limit=cap)
                    require(len(data) == pin["size_bytes"] and sha256(data).hexdigest() == pin["sha256"])
                    consumed.append(data)
                result = (identity, immutable, consumed)
            phase("SNAPSHOT_TRANSACTION")
        return result
    before, pins, raw = current(True)
    rechecked = current(False)
    phase("CASE_RECHECK")
    require(rechecked == (before, pins))
    return before, pins, raw


def write_new(path, data):
    # Only fixed children of private disposable scratch. Never replace any file.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    require(sha256_file(path) == sha256(data).hexdigest())


def main():
    preflight()
    phase("IMPORTS_AND_STORE")
    init_existing_authored_literals()
    # Import only verified stock source/helper; no test modules or test entrypoints.
    global Store, Studio, api_for, DirectorExecution, ReviewService, PrivateFactualDiagnostics, _active
    global Worker, fixture_manifest, synthesize_offline, offline_handlers, ToolRunner, probe_video, probe_audio
    global sha256_file, canonical, digest_json, validate_timeline, _identity_and_current, _review_record, read_sealed_bytes
    from cutline.db import Store
    from cutline.server import Studio
    from cutline.v3.integration import api_for
    from cutline.v3.director_execution import DirectorExecution
    from cutline.v3.execution import canonical, digest_json
    from cutline.v3.factual_diagnostics import PrivateFactualDiagnostics, _review_record
    from cutline.v3.factual_retained_reads import read_sealed_bytes
    from cutline.v3.audio import synthesize_offline
    from cutline.v3.media_probe import ToolRunner, probe_video, probe_audio, sha256_file
    from cutline.v3.render import offline_handlers
    from cutline.v3.review_factual_reader import _active, _identity_and_current
    from cutline.v3.review_service import ReviewService
    from cutline.v3.timeline import validate_timeline
    from cutline.v3.worker import Worker
    from tools.v3_render_fixture import fixture_manifest

    # Genuine app store, capacity authority, offline direct plan and Review rows
    # in a new namespace. Do not start WSGI, OAuth, worker daemon or HTTP.
    legacy = Store(SCRATCH / "stock-fixture")
    studio = Studio(legacy, None)
    require(studio.v3_offline_enabled and studio.v3_review_ui_enabled and studio.v3_director_journal_enabled
            and not studio.accounts.public_signup and not studio.accounts.login_enabled
            and not studio.live.deployment_enabled and studio.credential is None)
    api = api_for(studio, None, "default", legacy)
    director = DirectorExecution(api.store, admission=api.admission)
    reader = ReviewService(api.store)
    capability = PrivateFactualDiagnostics.from_startup(studio)
    require(_active(capability, reader, director))

    planned = [render_case(reader, director, *row) for row in
               (("reference", "24", _TRUE), ("visual-variant", "42", _TRUE), ("voice-variant", "24", _FALSE))]
    old_tx = legacy.tx

    @contextmanager
    def observing(write=True, *args, **kwargs):
        require(write is False)
        with old_tx(False, *args, **kwargs) as cx:
            cx.execute("PRAGMA query_only=ON")
            require(cx.execute("PRAGMA query_only").fetchone()[0] == 1)
            yield cx

    # Covers observations on this disposable writer only, after all setup.
    legacy.tx = observing
    rows_before = snapshots(reader)
    require(not rows_before["budget_records"] and not rows_before["v3_spend_reservations"])
    phase("BOUNDED_SCAN")
    scanned = [_scan_native_controls(reader, run, session, emitted) for run, session, emitted, _ in planned]
    phase("PACK_COMPARE")
    a, b, c = scanned
    require([a[k] for k in ("complete_audio_sha", "pcm_sha")] == [b[k] for k in ("complete_audio_sha", "pcm_sha")]
            and [a[k] for k in ("complete_video_sha", "frame_sha")] == [c[k] for k in ("complete_video_sha", "frame_sha")]
            and a["complete_video_sha"] != b["complete_video_sha"] and a["complete_audio_sha"] != c["complete_audio_sha"]
            and [s["actual_marker"] for s in scanned] == ["24", "42", "24"]
            and all(len({s[k] for s in scanned}) == 1 for k in ("manifest_sha", "schedule_sha", "caption_sha")))
    phase("SEALED_READ")
    captured = [capture(reader, director, run, session) for run, session, _, _ in planned]
    phase("BATCH_INVARIANTS")
    require(_active(capability, reader, director) and snapshots(reader) == rows_before)
    phase("PACK_LIMIT")
    require(len({row[0][1].render_sha256 for row in captured}) == 3
            and sum(map(len, (blob for _, _, pair in captured for blob in pair))) <= PACK_CAP)
    phase("STAGE_BYTES")
    # No custodian map/key files are written or uploaded by this public lane.
    # Alias choice lives in process memory only. This private staging index
    # contains exactly safe payload names/lengths/hashes, not case variants.
    stage = SCRATCH / "neutral-stage"
    stage.mkdir(mode=0o700)
    shuffled = list(captured)
    secrets.SystemRandom().shuffle(shuffled)
    records = []
    for num, (_, _, files) in enumerate(shuffled, 1):
        for suffix, payload in zip((".mp4", ".vtt"), files, strict=True):
            leaf = f"case-{num:02}" + suffix
            write_new(stage / leaf, payload)
            records.append({"name": leaf, "bytes": len(payload), "sha256": sha256(payload).hexdigest()})
    phase("STAGE_INVARIANTS")
    require(snapshots(reader) == rows_before)
    write_new(SCRATCH / "neutral-internal-index.json", json.dumps(records, separators=(",", ":")).encode())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(_PHASE_EXIT[_PHASE]) from None

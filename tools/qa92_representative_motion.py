#!/usr/bin/python3
"""Cutline #92 fictional calibration, subset v1. Fresh jailed offline scratch only."""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import wave

HEAD = "30703b94767319bcc32671b2eed844549762248f"
TREE = "ba5c647ee9a55ba19b20929a6f7f768ff639a3bb"
SRC, SCRATCH = Path("/src"), Path("/scratch")
VIDEO_CAP, VTT_CAP, PACK_CAP = 16 * 1024 * 1024, 256 * 1024, 52 * 1024 * 1024
FRAME_COUNT, FIRST_END = 720, 270
FREEZE_LO, FREEZE_HI = 82, 129
FLASH_FRAMES = (225, 226, 227)
_FIXED_NATIVE_SAMPLES = 64000
LINE = "The amber cube slides into the blue tray."
CASE_NAMES = ("baseline", "frozen_transfer", "localized_flicker")
_TABLES = ("sqlite_master", "v3_runs", "v3_nodes", "v3_attempts", "v3_assets",
           "v3_review_sessions", "v3_review_evidence", "v3_review_decisions",
           "budget_records", "v3_spend_reservations")
_PHASE_EXIT = {"PREFLIGHT": 71, "SETUP": 72, "RENDER": 73, "REVIEW": 74,
               "BIND": 75, "DECODE": 76, "COMPARE": 77, "BATCH": 78, "RECEIPT": 79}
_PHASE = "PREFLIGHT"


class Held(Exception):
    pass


def require(ok):
    if not ok:
        raise Held("Private fixture gate did not pass.")


def phase(name):
    global _PHASE
    _PHASE = name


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
                       "CUTLINE_V3_REVIEW_UI": "1",
                       "CUTLINE_ENABLE_LIVE": "0"})
    sys.path.insert(0, str(SRC))


def _fixed_voice(native_take, destination):
    # Only authored synthetic narration. Preserve every source sample.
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


def snapshots(reader):
    with reader.store.tx(False, share_reads=True) as cx:
        # Tables below are fixed authored identifiers. No data is printed.
        return {t: tuple(map(tuple, cx.execute("SELECT * FROM " + t + " ORDER BY rowid"))) for t in _TABLES}



def authored_handlers(role, narration):
    require(role in CASE_NAMES)
    base = offline_handlers()

    def video(context, destination):
        shot = context.node.request["shot"]
        first = shot["id"] == "shot_0"
        require(first or shot["id"] == "shot_1")
        duration, fps, frames = (9, 30, 270) if first else (15, 24, 360)
        generation = shot["generation"]
        require(generation["duration_frames"] == duration * 30
                and (generation["width"], generation["height"]) == (720, 1280)
                and generation["mode"] == "text_to_video" and not generation["reference_asset_ids"])
        first_x = "44+1.75*n" if role != "frozen_transfer" else "44+1.75*if(between(n,76,135),76,n)"
        x = first_x if first else "516+6*abs(sin(n/70))"
        flash = (",drawbox=x=28:y=840:w=160:h=96:color=0xE8DDBB:t=fill:enable='between(n,225,227)'"
                 if first and role == "localized_flicker" else "")
        graph = ("[0:v]drawbox=x=490:y=504:w=190:h=128:color=0x184A8D:t=fill[tray];"
                 f"[tray][1:v]overlay=x='{x}':y=520:eval=frame:shortest=1{flash},format=yuv420p[v]")
        args = ["-nostdin", "-v", "error", "-n", "-threads", "2", "-filter_threads", "1",
                "-filter_complex_threads", "1", "-f", "lavfi", "-i",
                f"color=c=0x20384A:s=720x1280:r={fps}:d={duration}", "-f", "lavfi", "-i",
                f"color=c=0xFBBF24:s=112x96:r={fps}:d={duration}"]
        if not first:
            hue = int(sha256(shot["id"].encode()).hexdigest()[:4], 16) % 360
            args += ["-f", "lavfi", "-i", f"sine=frequency={220 + hue}:sample_rate=48000:duration={duration}"]
        args += ["-filter_complex", graph, "-map", "[v]", "-frames:v", str(frames), "-c:v", "libx264",
                 "-threads", "2", "-preset", "ultrafast", "-crf", "24" if first else "28", "-pix_fmt", "yuv420p"]
        args += ["-an"] if first else ["-map", "2:a:0", "-c:a", "aac", "-b:a", "96k"]
        args += ["-t", str(duration), "-f", "mp4", str(destination)]
        runner = ToolRunner(cancelled=lambda: context.store.get_run(context.run_id)["cancel_requested"])
        runner.run("ffmpeg", args, cwd=destination.parent, timeout=35)
        report = probe_video(destination, runner=runner)
        require((report["width"], report["height"], report["frame_count"], report["fps_num"],
                 report["fps_den"], report["native_audio_streams"]) == (720, 1280, frames, fps, 1, 0 if first else 1))
        if not first:
            report.update(provenance="synthetic_offline", fixture="moving_flat_shapes", creative_quality="not_evaluated")
        return report

    def audio(context, destination):
        planned = context.node.request
        require(context.node.asset_id == "voice" and planned["audio"]["text"] == LINE)
        data = _fixed_voice(narration, destination)
        data.update(voice=planned["voice"], raw_pcm=True, normalization_applied=False,
                    provenance="synthetic_offline", alignment={
                        "schema_version": "cutline.alignment.v1", "method": "offline-flite-measured-utterances-v1",
                        "precision": "utterance_window", "word_precision": False, "status": "measured_windows",
                        "transcript_sha256": sha256(LINE.encode()).hexdigest(), "join_pause_samples": 3200,
                        "cues": [{"text": LINE, "start_sample": 0, "end_sample": _FIXED_NATIVE_SAMPLES}],
                    })
        return data

    return {**base, "video": video, "audio": audio}


def authored_plan():
    plan = fixture_manifest(2, speech_metadata={"sample_count": _FIXED_NATIVE_SAMPLES, "sample_rate": 16000})
    plan["revision_id"] = "representative_calibration_v1_motion_subset"
    plan["audio"][0]["text"] = LINE
    descriptions = ("An amber cube slides toward a blue tray.",
                    "The same cube settles in the tray in an intentional long hold.")
    for shot, event, text in zip(plan["shots"], plan["events"], descriptions, strict=True):
        shot["purpose"] = text
        shot["prompt"] = text + " Fictional flat-color tabletop calibration."
        event["description"] = text
    plan["scenes"][0]["description"] = "A fictional tabletop sequence with a moving cube and its blue tray."
    return plan


def retained_case(reader, compiled, case, manifest_sha):
    phase("BIND")
    role, run, session = case
    with reader.store.tx(False, share_reads=True) as cx:
        _, before = _review_record(reader, cx, run, session)
        require(before["manifest_sha256"] == manifest_sha)
        timeline = _retained_snapshot(reader, cx, before, compiled)
        pins = before["artifacts"]
        require(timeline["duration_frames"] == FRAME_COUNT and timeline["audio_policy"] == "external_narration")
        render_pin, cue_pin = pins["_render"], pins["_captions"]
        exact = {}
        for logical, kind, limit in (("_render", "video", VIDEO_CAP), ("_captions", "captions", VTT_CAP)):
            pin = pins[logical]
            item = reader.assets.get(pin["revision_id"])
            require(item.kind == kind and item.asset_id == logical and item.provenance == "synthetic_offline"
                    and (item.sha256, item.size_bytes) == (pin["sha256"], pin["size_bytes"]))
            data = read_sealed_bytes(reader.assets, item, limit=limit)
            require(len(data) == item.size_bytes and sha256(data).hexdigest() == item.sha256)
            exact[logical] = item
            if logical == "_captions":
                require(data == webvtt(timeline).encode("utf-8")
                        and LINE.encode() in b" ".join(data.split()))
        _, later = _review_record(reader, cx, run, session)
        require(later == before)
    phase("DECODE")
    render = reader.assets.path(exact["_render"], verify=True)
    runner = ToolRunner()
    common = ["-nostdin", "-v", "error", "-threads", "2", "-filter_threads", "1", "-xerror",
              "-protocol_whitelist", "file,pipe", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
              "-i", str(render)]
    def gray(filter_chain, cap):
        return runner.run("ffmpeg", [*common, "-map", "0:v:0", "-an", "-vf", filter_chain,
                          "-pix_fmt", "gray", "-f", "rawvideo", "-"], cwd=render.parent,
                          timeout=45, output_limit=cap)
    # Decode every frame. Center is an 8-bit luma/geometry witness, not an aesthetic score.
    row = gray("crop=720:2:0:568,scale=180:2:flags=area,format=gray", 280000)
    require(len(row) == FRAME_COUNT * 360)
    centers = []
    for i in range(FRAME_COUNT):
        frame = row[i*360:i*360+180]
        bright = [j for j, value in enumerate(frame) if value >= 140]
        require(24 <= len(bright) <= 32 and bright == list(range(bright[0], bright[-1]+1)))
        centers.append(bright[0] + bright[-1])  # twice the 180-wide source centroid
    tile = gray("crop=2:2:100:880,format=gray", 4096)
    require(len(tile) == FRAME_COUNT * 4)
    flashes = []
    for i in range(FRAME_COUNT):
        px = tile[4*i:4*i+4]
        require(max(px) < 100 or min(px) > 160)
        if min(px) > 160:
            flashes.append(i)
    audio = runner.run("ffmpeg", [*common, "-map", "0:a:0", "-vn", "-c:a", "pcm_s16le",
                       "-ac", "2", "-ar", "48000", "-f", "hash", "-hash", "sha256", "-"],
                       cwd=render.parent, timeout=45, output_limit=256)
    audio_sha, = re.fullmatch(rb"SHA256=([a-f0-9]{64})\n", audio).groups()
    require(sha256_file(render) == render_pin["sha256"])
    schedule = {"duration_frames": timeline["duration_frames"], "audio_policy": timeline["audio_policy"],
                "video": [{k:v for k,v in x.items() if k != "asset_revision_id"} for x in timeline["video"]],
                "audio": [{k:v for k,v in x.items() if k != "asset_revision_id"} for x in timeline["audio"]],
                "captions": timeline["captions"]}
    summary = {"case": role, "execution": compiled.digest, "manifest": manifest_sha,
               "review_binding_sha256": digest_json(before), "rubric": before["rubric"],
               "pins": pins, "profile": "720x1280@30", "frames": FRAME_COUNT,
               "schedule_sha256": digest_json(schedule), "decoded_audio_sha256": audio_sha.decode("ascii"),
               "subject_trace_sha256": digest_json(centers), "flash_trace_sha256": sha256(tile).hexdigest(),
               "flash_frames_zero_based": flashes, "provenance": "synthetic_offline",
               "combined_media_bytes": render_pin["size_bytes"] + cue_pin["size_bytes"]}
    return summary, tuple(centers), tuple(flashes)


def qualify(cases):
    a, b, c = cases
    require(tuple(x[0]["case"] for x in cases) == CASE_NAMES)
    for key in ("manifest", "execution", "rubric", "schedule_sha256", "decoded_audio_sha256"):
        require(len({canonical(x[0][key]) for x in cases}) == 1)
    require(len({x[0]["pins"]["_render"]["sha256"] for x in cases}) == 3
            and len({x[0]["pins"]["_captions"]["sha256"] for x in cases}) == 1)
    require(sum(x[0]["combined_media_bytes"] for x in cases) <= PACK_CAP)
    require(a[2] == b[2] == () and c[2] == FLASH_FRAMES)
    width = lambda x: max(x) - min(x)
    require(width(a[1][FREEZE_LO:FREEZE_HI]) >= 24 and width(c[1][FREEZE_LO:FREEZE_HI]) >= 24
            and width(b[1][FREEZE_LO:FREEZE_HI]) <= 2)
    require(all(width(x[1][15:62]) >= 20 and width(x[1][160:215]) >= 20 for x in cases))
    require(all(abs(n-m) <= 2 for n,m in zip(a[1], c[1], strict=True)))
    untouched = tuple(range(0, 70)) + tuple(range(142, FRAME_COUNT))
    require(all(abs(a[1][i]-b[1][i]) <= 2 for i in untouched))
    require([a[1][i] for i in (20, 100, 200)] == sorted(a[1][i] for i in (20, 100, 200)))


def main():
    preflight()
    phase("SETUP")
    global offline_handlers, ToolRunner, probe_video, probe_audio, sha256_file, webvtt
    global canonical, digest_json, _review_record, _retained_snapshot, read_sealed_bytes, fixture_manifest
    from cutline.db import Store
    from cutline.server import Studio
    from cutline.v3.integration import api_for
    from cutline.v3.execution import canonical, compile_execution, digest_json, TrustedScope
    from cutline.v3.factual_diagnostics import _retained_snapshot, _review_record
    from cutline.v3.factual_retained_reads import read_sealed_bytes
    from cutline.v3.audio import synthesize_offline
    from cutline.v3.media_probe import ToolRunner, probe_video, probe_audio, sha256_file
    from cutline.v3.render import offline_handlers
    from cutline.v3.review_service import ReviewService
    from cutline.v3.timeline import webvtt
    from cutline.v3.worker import Worker
    from tools.v3_render_fixture import CAPABILITIES, fixture_manifest
    legacy = Store(SCRATCH / "stock-fixture")
    studio = Studio(legacy, None)
    require(studio.v3_offline_enabled and studio.v3_review_ui_enabled
            and not studio.accounts.public_signup and not studio.accounts.login_enabled
            and not studio.live.deployment_enabled and studio.credential is None
            and studio.worker is None and studio.supervisor is None)
    api = api_for(studio, None, "default", legacy)
    require(api.store.scope == TrustedScope("owner", "default"))
    reader = ReviewService(api.store)
    manifest = authored_plan()
    compiled = compile_execution(canonical(manifest), capabilities=CAPABILITIES, scope=api.store.scope)
    require(compiled.valid)
    revision = compiled.revision
    manifest_sha = digest_json(revision.manifest)
    voice = SCRATCH / "authored.wav"
    synthesize_offline(LINE, voice)
    raw_voice_sha = sha256_file(voice)
    planned = []
    for label in CASE_NAMES:
        phase("RENDER")
        run = api.store.create(revision, request_id="rep-v1-" + label)
        Worker(api.store, handlers=authored_handlers(label, voice)).run_until_idle(run, max_ticks=32)
        require(api.store.get_run(run)["state"] == "review" and sha256_file(voice) == raw_voice_sha)
        phase("REVIEW")
        session = reader.create_session(run, {"request_id": "rep-v1-review-" + label})["session_id"]
        planned.append((label, run, session))
    old_tx = legacy.tx
    @contextmanager
    def observing(write=True, *args, **kwargs):
        require(write is False)
        with old_tx(False, *args, **kwargs) as cx:
            cx.execute("PRAGMA query_only=ON")
            require(cx.execute("PRAGMA query_only").fetchone()[0] == 1)
            yield cx
    legacy.tx = observing
    phase("BATCH")
    saved = snapshots(reader)
    require(not saved["budget_records"] and not saved["v3_spend_reservations"]
            and not saved["v3_review_decisions"])
    results = [retained_case(reader, revision, planned_case, manifest_sha) for planned_case in planned]
    phase("COMPARE")
    qualify(results)
    phase("BATCH")
    require(snapshots(reader) == saved and sha256_file(voice) == raw_voice_sha)
    phase("RECEIPT")
    # The receipt is for private custody only. The runner prints no case data,
    # IDs, hashes, media, filenames or failure details and uploads nothing.
    receipt = {"schema": "cutline.qa92.representative-motion.v1", "source_commit": HEAD,
               "source_tree": TREE, "authored_voice_sha256": raw_voice_sha,
               "cases": [x[0] for x in results], "successful_machine_observation": True,
               "human_playback": "not_assessed", "creative_acceptance": "inconclusive",
               "provider_requests": 0}
    sealed = canonical(receipt).encode("utf-8")
    envelope = canonical({"receipt": receipt, "receipt_sha256": sha256(sealed).hexdigest()}).encode("utf-8")
    ending = SCRATCH / "private-motion-receipt.json"
    fd = os.open(ending, os.O_WRONLY | os.O_NOFOLLOW | os.O_EXCL | os.O_CREAT, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(envelope)
        fh.flush()
        os.fsync(fh.fileno())
    require(0 < ending.stat().st_size <= 24000 and ending.read_bytes() == envelope)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(_PHASE_EXIT[_PHASE]) from None

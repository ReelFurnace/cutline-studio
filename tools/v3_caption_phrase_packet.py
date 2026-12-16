"""Produce a bounded, exact-source offline Flite listening packet for #82."""
import argparse
from copy import deepcopy
from fractions import Fraction
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cutline.db import Conflict, Store
from cutline.v3.assets import AssetStore
from cutline.v3.caption_alignment import pinned_webvtt
from cutline.v3.execution import TrustedScope, canonical, digest_json
from cutline.v3.media_probe import MediaError, sha256_file
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers
from cutline.v3.review_service import ReviewError, ReviewService
from cutline.v3.speech import compile_speech
from cutline.v3.speech_execution import compile_pinned_speech
from cutline.v3.speech_media import synthesize_pinned_fixture
from cutline.v3.store import V3Store
from cutline.v3.timeline import read_timeline
from cutline.v3.worker import Worker
from tools.v3_candidate_evidence import EvidenceError, source_identity
from tools.v3_pinned_caption_evidence import FixtureRenderHold, _copy_new, _json_new
from tools.v3_render_fixture import fixture_manifest

PHRASES = (
    ("crossing", "The morning light is falling softly across the quiet room."),
    ("repeat", "Go, go, the bell is ringing."),
    ("number", "Now count one thousand twenty-four."),
)
MISSING_REPEAT = "Go, the bell is ringing."
SCHEMA = "cutline.caption-phrase-packet.v1"
REQUIRED_FILES = frozenset(("export.mp4", "captions.vtt", "timeline.json", "verification.json",
    "manifest.json", "caption-evidence.json", "placement-witness.json", "listen-first.json", "reference.json",
    "control.wav", *(key + ".wav" for key, _ in PHRASES)))
MAX_REVIEW_BYTES = 32 * 1024
MAX_PACKET_FILE = 256 * 1024 * 1024
NUMBER = re.compile(r"(?<!\w)(?:1,024|1024|one thousand twenty[- ]four)(?!\w)")


def normalize_fixture_phrase(phrase):
    """Comparison for this fixed en-US fixture only; not an ASR algorithm."""
    if not isinstance(phrase, str) or len(phrase) > 250:
        raise EvidenceError("PHRASE_OBSERVATION_INVALID")
    phrase = unicodedata.normalize("NFC", phrase).casefold()
    if any(unicodedata.category(char) in ("Cc", "Cf") and char not in "\n\r\t" for char in phrase):
        raise EvidenceError("PHRASE_OBSERVATION_INVALID")
    # Map only this numeric alias. Do not make punctuation inside a different
    # number disappear and accept a different value.
    phrase = NUMBER.sub("1024", phrase)
    return tuple(re.findall(r"[^\W\d_]+|\d+(?:[.,]\d+)*", phrase))


def compare_observations(observations):
    """Score transcribed observations, not acoustic confidence or authorship."""
    expected = dict(PHRASES)
    expected["missing_repeat_control"] = expected["repeat"]
    if type(observations) is not dict or set(observations) - expected.keys():
        raise EvidenceError("PHRASE_OBSERVATION_INVALID")
    statuses = {}
    for key, phrase in expected.items():
        seen = observations.get(key)
        normalized = () if seen is None else normalize_fixture_phrase(seen)
        statuses[key] = ("not_assessed" if not normalized else
                         "match" if normalized == normalize_fixture_phrase(phrase) else "mismatch")
    return statuses


def require(condition, code):
    if not condition:
        raise EvidenceError(code)


class FixtureShortHoldMismatch(EvidenceError):
    """Only fixed-vocabulary state and bounded fixture frame counts may leave CI."""
    def __init__(self, state, planned, expected_frames, actual_frames, *, timeline, export):
        super().__init__("PHRASE_FIXTURE_SHORT_DID_NOT_HOLD")
        message = state.get("public_error") or ""
        prefix = message[:80].partition(":")[0] if isinstance(message, str) else ""
        observed = state.get("state")
        self.diagnostic = {
            "phase": "short_slot",
            "expected_state": "hold",
            "observed_state": observed if observed in {"queued", "running", "hold", "review", "cancelled"} else "other",
            "observed_code": prefix if prefix in {
                "SPEECH_WINDOW_SHORT", "SPEECH_WINDOW_EXTRA_SILENCE", "SPEECH_TIMING_HOLD", "SPEECH_SIGNAL",
                "MEDIA_TOOL_FAILED", "MEDIA_TIMEOUT", "LOCAL_PROCESSING_FAILED", "VIDEO_SHORT", "CONFLICT",
            } else "other" if prefix else None,
            "planned_frames": _fixture_frame_count(planned),
            "expected_required_frames": _fixture_frame_count(expected_frames),
            "observed_required_frames": _fixture_frame_count(actual_frames),
            "measured_shortfall_visible": (isinstance(message, str) and prefix == "SPEECH_WINDOW_SHORT"
                and f"The {planned}-frame narration slot is " in message
                and "ms too short." in message
                and f"The saved audio needs {expected_frames} frames at 30 fps." in message),
            "timeline_created": bool(timeline),
            "export_created": bool(export),
        }


def _fixture_frame_count(value):
    return value if type(value) is int and 1 <= value <= 450 else None


def _measured_frame_count(meta):
    return -(-meta["sample_count"] * 30 // meta["sample_rate"])


def _small_json(path):
    require(path.is_file() and not path.is_symlink(), "PHRASE_REVIEW_FILE_MISSING")
    with path.open("rb") as stream:
        data = stream.read(MAX_REVIEW_BYTES + 1)
    require(len(data) <= MAX_REVIEW_BYTES, "PHRASE_REVIEW_FILE_TOO_LARGE")
    return json.loads(data)


def record_review(packet_directory, observations_path, output):
    """Save manual comparison separately; do not mutate evidence or approve a run."""
    directory, output = Path(packet_directory).absolute(), Path(output).absolute()
    require(directory.resolve() == directory and output.resolve() == output and not output.exists()
            and not output.is_relative_to(directory), "PHRASE_REVIEW_OUTPUT_NOT_NEW")
    manifest = _small_json(directory / "packet.json")
    require(type(manifest) is dict and manifest.get("schema_version") == SCHEMA
            and manifest.get("auditory_transcript_status") == "not_assessed", "PHRASE_REVIEW_PACKET_INVALID")
    source = manifest.get("source")
    require(type(source) is dict and set(source) == {"commit", "tree", "components_sha256"}
            and all(isinstance(source[key], str) and re.fullmatch(r"[0-9a-f]{40}", source[key])
                    for key in ("commit", "tree")) and isinstance(source["components_sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", source["components_sha256"]), "PHRASE_REVIEW_PACKET_INVALID")
    files = manifest.get("files")
    require(type(files) is dict and files.keys() == REQUIRED_FILES
            and manifest.get("files_digest") == digest_json(files), "PHRASE_REVIEW_PACKET_INVALID")
    for name, stamp in files.items():
        path = directory / name
        require(type(stamp) is dict and type(stamp.get("size_bytes")) is int
                and 0 < stamp["size_bytes"] <= MAX_PACKET_FILE and path.is_file() and not path.is_symlink()
                and path.stat().st_size == stamp["size_bytes"] and stamp.get("sha256") == sha256_file(path),
                "PHRASE_REVIEW_BYTES_CHANGED")
    observations = _small_json(Path(observations_path))
    require(type(observations) is dict and set(observations) == {"original", "export", "control"},
            "PHRASE_OBSERVATION_INVALID")
    allowed = {key for key, _ in PHRASES}
    for lane in ("original", "export"):
        require(type(observations[lane]) is dict and observations[lane].keys() <= allowed,
                "PHRASE_OBSERVATION_INVALID")
    raw = {key: value for key, value in compare_observations(observations["original"]).items() if key in allowed}
    export = {key: value for key, value in compare_observations(observations["export"]).items() if key in allowed}
    control = compare_observations({"missing_repeat_control": observations["control"]})["missing_repeat_control"]
    _json_new(output, {"schema_version": "cutline.caption-phrase-review.v1",
        "source": source, "files_digest": manifest["files_digest"],
        "packet_sha256": sha256_file(directory / "packet.json"),
        "original": raw, "export": export, "missing_repeat_control": control,
        "negative_control_matches_actual_input": control == "mismatch" and
            normalize_fixture_phrase(observations["control"]) == normalize_fixture_phrase(MISSING_REPEAT),
        "authorship": "not_verified", "basis": "submitted_listening_observations",
        "word_alignment": False, "production_qualified": False})
    return source


def _scene(measured):
    duration, opening = 450, 60
    frames = {key: _measured_frame_count(value) for key, value in measured.items()}
    first_source = measured["crossing"]
    first_utterance, = first_source["speech"]["utterances"]
    first_end = Fraction(first_utterance["end_sample"] * 30, first_source["sample_rate"])
    cuts = [opening + int(first_end * n / 4) for n in (1, 2, 3)]
    require(opening < cuts[0] < cuts[1] < cuts[2], "PHRASE_FIXTURE_CUTS")
    base = fixture_manifest(4)
    base["timeline"]["duration_frames"] = duration
    base["duration_policy"].update(target_frames=duration, minimum_frames=duration)
    for slot, shot, start, end in zip(base["timeline"]["video"], base["shots"],
                                      [0, *cuts], [*cuts, duration], strict=True):
        slot.update(start_frame=start, duration_frames=end - start)
        shot["generation"]["duration_frames"] = max(90, -(-(end - start) // 30) * 30)
    crossing, repeat, number = (frames[key] for key, _ in PHRASES)
    initial = (("opening", "silence", "", opening), ("crossing", "narration", PHRASES[0][1], crossing),
               ("quiet_one", "silence", "", 18), ("repeat", "narration", PHRASES[1][1], repeat),
               ("quiet_two", "silence", "", 15), ("number", "narration", PHRASES[2][1], number))
    tail = duration - sum(row[3] for row in initial)
    require(tail >= 15 and number >= 2, "PHRASE_FIXTURE_DURATION")
    base["audio"], base["timeline"]["audio"] = [], []
    cursor = 0
    for key, kind, phrase, length in (*initial, ("ending", "silence", "", tail)):
        base["audio"].append({"id": key, "kind": kind, "text": phrase, "planned_duration_frames": length,
                              "measured_duration_frames": None, "depends_on": []})
        base["timeline"]["audio"].append({"id": key + "_placement", "audio_id": key, "start_frame": cursor,
                                           "duration_frames": length, "source_in_frame": 0})
        cursor += length
    return base, cuts


def _held_edit(corrected):
    # Deliberately give the final phrase one frame less than its measured
    # minimum, transferring that frame into the adjacent declared quiet.
    # The corrective render explicitly restores that frame in a new revision.
    held = deepcopy(corrected)
    held["audio"][-2]["planned_duration_frames"] -= 1
    held["audio"][-1]["planned_duration_frames"] += 1
    audio = held["timeline"]["audio"]
    audio[-2]["duration_frames"] -= 1
    audio[-1]["duration_frames"] += 1
    audio[-1]["start_frame"] -= 1
    return held


def _compile(manifest, scope, bindings):
    compilation = compile_pinned_speech(canonical(manifest), capabilities=offline_profiles(), scope=scope,
                                        asset_bindings=bindings, caption_evidence=True)
    require(compilation.valid, "PHRASE_FIXTURE_COMPILE")
    return compilation.revision


def _verify_phrase_windows(manifest, cuts, timeline, proof, measured, bindings):
    by_key = {row["audio_id"]: row for row in manifest["timeline"]["audio"]}
    exported = {row["asset_id"]: row for row in timeline["captions"]}
    require(len(timeline["captions"]) == len(exported) == len(PHRASES) == len(proof["segments"]),
            "PHRASE_FIXTURE_CUE_COUNT")
    require([row["start_frame"] for row in timeline["video"]][1:] == cuts, "PHRASE_FIXTURE_VIDEO_CUTS")
    listening = []
    for (key, phrase), segment in zip(PHRASES, proof["segments"], strict=True):
        origin = Fraction(by_key[key]["start_frame"], 30)
        native = measured[key]
        source, = native["speech"]["utterances"]
        raw_end = origin + Fraction(source["end_sample"], native["sample_rate"])
        end_ms = (raw_end * 1000).__floor__()
        start_ms = (origin * 1000).__ceil__()
        cue = exported[key]
        require(source["start_sample"] == 0 and source["end_sample"] == native["sample_count"]
                and segment["asset_id"] == key and segment["asset_revision_id"] == bindings[key]
                and segment["sample_count"] == native["sample_count"] and segment["sample_rate"] == native["sample_rate"]
                and cue["start_ms"] == start_ms and cue["end_ms"] == end_ms
                and " ".join(cue["text"].split()) == phrase, "PHRASE_FIXTURE_TIMECODES")
        require(not listening or listening[-1]["export_end_ms"] < start_ms, "PHRASE_FIXTURE_QUIET")
        listening.append({"id": key, "export_start_ms": start_ms, "export_end_ms": end_ms,
                          "original_wav": key + ".wav", "source_start_sample": 0,
                          "source_end_sample": source["end_sample"], "source_sample_rate": native["sample_rate"]})
    require(all(listening[0]["export_start_ms"] < Fraction(cut * 1000, 30) < listening[0]["export_end_ms"]
                for cut in cuts), "PHRASE_FIXTURE_CROSSING")
    require(Fraction(cuts[-1] * 1000, 30) < listening[1]["export_start_ms"]
            and listening[-1]["export_end_ms"] < Fraction(manifest["timeline"]["duration_frames"] * 1000, 30),
            "PHRASE_FIXTURE_SHARED_SHOT")
    return listening


def build(expected_commit, output):
    source = {key: value for key, value in source_identity(expected_commit).items() if key != "components"}
    output = Path(output).absolute()
    require(output.resolve() == output and not output.is_relative_to(ROOT) and not output.exists(),
            "PHRASE_PACKET_OUTPUT_NOT_NEW")
    scope = TrustedScope("offline_caption_phrase_fixture", "default")
    with TemporaryDirectory(prefix="v3-caption-phrases-", dir=output.parent) as temporary:
        private = Path(temporary)
        workspace = Store(private / "workspace")
        store = V3Store(workspace, scope)
        assets = AssetStore(store)
        raw, measured = {}, {}
        for key, phrase in PHRASES:
            wav = private / f"{key}.wav"
            measured[key] = synthesize_pinned_fixture(compile_speech(key, phrase), wav, audio_id=key, text=phrase)
            # The #239 numeric hold intentionally requires a durable original
            # producer attempt in the same run. Calibrate the final slot here
            # but never bind its calibration take: its held Worker will
            # produce the actual number WAV and own its provenance.
            if key != "number":
                raw[key] = assets.ingest(wav, asset_id=key, kind="audio", metadata=measured[key],
                                         provenance="synthetic_offline")
        bindings = {key: asset.revision_id for key, asset in raw.items()}
        corrected, cuts = _scene(measured)
        held_manifest = _held_edit(corrected)
        held = _compile(held_manifest, scope, bindings)
        held_id = store.create(held, request_id="phrase-packet-short-slot")
        Worker(store, handlers=offline_handlers()).run_until_idle(held_id)
        held_view = store.get_run(held_id)
        required_frames = _measured_frame_count(measured["number"])
        number_id = store.artifact_for_run(held_id, "number")
        number = assets.get(number_id) if number_id else None
        diagnostic = FixtureShortHoldMismatch(held_view, held_manifest["timeline"]["audio"][-2]["duration_frames"],
            required_frames, _measured_frame_count(number.metadata) if number else None,
            timeline=store.artifact_for_run(held_id, "_timeline"), export=store.artifact_for_run(held_id, "_render"))
        short = diagnostic.diagnostic
        if (short["observed_state"] != "hold" or not short["measured_shortfall_visible"]
                or short["observed_required_frames"] != required_frames or short["timeline_created"]
                or short["export_created"] or number is None or number.producer_node_id != "audio:number"):
            raise diagnostic
        raw["number"], measured["number"], bindings["number"] = number, number.metadata, number.revision_id
        for shot in corrected["shots"]:
            key = shot["id"]
            bindings[key] = store.artifact_for_run(held_id, key)
            require(isinstance(bindings[key], str), "PHRASE_FIXTURE_SHOT_REUSE")

        revision = _compile(corrected, scope, bindings)
        run_id = store.create(revision, request_id="phrase-packet-adjacent-frame-correction")
        handlers = offline_handlers()
        worker = Worker(store, handlers=handlers)
        for _ in range(len(corrected["shots"]) + len(corrected["audio"])):
            require(worker.tick(run_id), "PHRASE_FIXTURE_SOURCE_HOLD")
        require(store.artifact_for_run(run_id, "_timeline") is None, "PHRASE_FIXTURE_RESTART_LATE")
        store = V3Store(Store(workspace.root, require_existing=True), scope, initialize=False)
        assets = AssetStore(store)
        require(store.load_revision(run_id).digest == revision.digest, "PHRASE_FIXTURE_REVISION_CHANGED")
        Worker(store, handlers=offline_handlers()).run_until_idle(run_id)
        state = store.get_run(run_id)
        if state["state"] != "review":
            raise FixtureRenderHold(state)
        require(store.get_run(held_id)["state"] == "hold"
                and all(store.artifact_for_run(run_id, key) == asset
                        and store.artifact_for_run(held_id, key) == asset for key, asset in bindings.items()),
                "PHRASE_FIXTURE_ASSET_CHANGED")
        known = {}
        for logical in ("_timeline", "_render", "_captions", "_verification"):
            asset = assets.get(store.artifact_for_run(run_id, logical))
            known[logical] = asset, assets.path(asset, verify=True)
        timeline = read_timeline(known["_timeline"][1])
        proof = known["_timeline"][0].metadata["pinned_caption_evidence"]
        report = json.loads(known["_verification"][1].read_bytes())
        binding = ReviewService(store).create_session(run_id, {"request_id": "phrase-packet-review"})["binding"]
        require(binding["caption_evidence_available"] and proof["coverage"] == "complete"
                and proof["auditory_transcript"] == "not_assessed"
                and report["caption_delivery"] == binding["caption_delivery"]
                and report["pinned_audio_timing"]["status"] == "sampled_waveform_verified"
                and known["_captions"][1].read_bytes() == pinned_webvtt(timeline).encode("utf-8"),
                "PHRASE_FIXTURE_REVIEW_INCOMPLETE")
        listening = _verify_phrase_windows(corrected, cuts, timeline, proof, measured, bindings)
        with store.tx(False) as cx:
            require(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0] == 0,
                    "PHRASE_FIXTURE_ACCOUNTING_CHANGED")
        control = private / "control.wav"
        control_measurement = synthesize_pinned_fixture(compile_speech("missing_repeat_control", MISSING_REPEAT),
            control, audio_id="missing_repeat_control", text=MISSING_REPEAT)
        require(sha256_file(control) != raw["repeat"].sha256
                and compare_observations({"missing_repeat_control": MISSING_REPEAT})["missing_repeat_control"] == "mismatch",
                "PHRASE_FIXTURE_NEGATIVE_CONTROL")

        output.mkdir(mode=0o700)
        for logical, name in (("_render", "export.mp4"), ("_captions", "captions.vtt"),
                              ("_timeline", "timeline.json"), ("_verification", "verification.json")):
            _copy_new(known[logical][1], output / name)
        for key, asset in raw.items():
            _copy_new(assets.path(asset, verify=True), output / f"{key}.wav")
        _copy_new(control, output / "control.wav")
        _json_new(output / "manifest.json", corrected)
        _json_new(output / "caption-evidence.json", proof)
        _json_new(output / "placement-witness.json", {"short_manifest": held_manifest,
            "held_revision": held.digest, "corrected_revision": revision.digest, "held_code": "SPEECH_WINDOW_SHORT",
            "donor": "ending", "recipient": "number", "frames_moved": 1, "reused_asset_revisions": bindings,
            "hold_has_no_export": True, "old_run_still_held": True, "resynthesis": False,
            "calibration_take_not_used": True, "hold_witness": short})
        _json_new(output / "listen-first.json", {"instructions": "Listen to the originals, then the same export "
            "intervals with captions off; write only what you hear. Transcribe the separate control WAV as well. "
            "Open reference.json and the VTT only after recording observations.", "windows": listening,
            "observations": {"original": {key: None for key, _ in PHRASES},
                             "export": {key: None for key, _ in PHRASES}, "control": None}})
        _json_new(output / "reference.json", {"expected_export_phrases": dict(PHRASES),
            "control": {"actual_synthesis_input": MISSING_REPEAT, "compare_to": "repeat",
                        "sample_count": control_measurement["sample_count"],
                        "sample_rate": control_measurement["sample_rate"], "expected_comparison": "mismatch"},
            "normalization": "Case, punctuation, whitespace; 1,024 or 1024 equal one thousand twenty-four in this fixture.",
            "auditory_transcript_status": "not_assessed", "word_alignment": False})
        files = {file.name: {"sha256": sha256_file(file), "size_bytes": file.stat().st_size} for file in sorted(output.iterdir())}
        _json_new(output / "packet.json", {"schema_version": SCHEMA, "source": source, "files": files,
            "files_digest": digest_json(files), "provider_calls": 0, "production_qualified": False,
            "auditory_transcript_status": "not_assessed"})
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--expected-commit", help="Build exact-source hosted listening evidence")
    mode.add_argument("--review-packet", type=Path, help="Compare supplied observations for an existing packet")
    parser.add_argument("--observations", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if (args.review_packet is None) != (args.observations is None):
        parser.error("--review-packet and --observations are required together")

    def block_network(event, _):
        if event.startswith("socket."):
            raise EvidenceError("PHRASE_FIXTURE_NETWORK_DENIED")

    sys.addaudithook(block_network)
    try:
        if args.review_packet is not None:
            source = record_review(args.review_packet, args.observations, args.output)
            print(json.dumps({"outcome": "comparison_recorded", "commit": source["commit"], "tree": source["tree"],
                              "authorship": "not_verified", "production_qualified": False}))
            return 0
        source = build(args.expected_commit, args.output)
    except (EvidenceError, MediaError, ReviewError, Conflict, OSError, KeyError, ValueError) as error:
        report = {"outcome": "hold", "code": error.code if isinstance(error, (MediaError, ReviewError))
                  else str(error) if isinstance(error, EvidenceError) else "PHRASE_FIXTURE_UNAVAILABLE"}
        if isinstance(error, FixtureRenderHold) and error.cause:
            report["fixture_cause"] = error.cause
        if isinstance(error, FixtureShortHoldMismatch):
            report["short_slot"] = error.diagnostic
        print(json.dumps(report))
        return 2
    print(json.dumps({"outcome": "retained", "commit": source["commit"], "tree": source["tree"],
                      "auditory_transcript_status": "not_assessed", "provider_calls": 0,
                      "production_qualified": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

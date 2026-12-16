"""Retain an exact-source, provider-free known-phrase caption fixture for listening."""
import argparse
import json
from fractions import Fraction
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cutline.db import Conflict, Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical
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
from tools.v3_render_fixture import fixture_manifest

TRANSCRIPT = "Hello, the morning light is here. We close with one last word, goodbye."
EXPECTED_FIRST_WORD = "Hello"
EXPECTED_FINAL_WORD = "goodbye"

_SAFE_RENDER_CAUSES = frozenset({
    "CAPTION_EVIDENCE_CHANGED", "CAPTION_POLICY", "CAPTION_REVISION", "CAPTION_TIMING",
    "EXPORT_AUDIO_DURATION", "EXPORT_AUDIO_PROFILE", "EXPORT_CLIPPING", "EXPORT_VIDEO_PROFILE",
    "MEDIA_CANCELLED", "MEDIA_DISK_SPACE", "MEDIA_TIMEOUT", "MEDIA_TOOL_FAILED",
    "RENDER_MEASUREMENT", "RENDER_REVISION", "SPEECH_OUTPUT_EVIDENCE_CHANGED",
    "SPEECH_OUTPUT_PCM_INVALID", "SPEECH_OUTPUT_SHIFT_OR_LOSS", "SPEECH_OUTPUT_SILENCE_CHANGED",
    "SPEECH_OUTPUT_TIMING_INCONCLUSIVE", "SPEECH_SIGNAL", "SPEECH_TIMING_HOLD",
    "SPEECH_UNEXPLAINED_TAIL", "SPEECH_WINDOW_EXTRA_SILENCE", "SPEECH_WINDOW_SHORT",
    "TEMPORARY_LIMIT", "TOOL_CAPABILITY", "TOOL_UNAVAILABLE",
})


class FixtureRenderHold(EvidenceError):
    def __init__(self, state):
        super().__init__("CAPTION_FIXTURE_RENDER_HOLD")
        public = state.get("public_error")
        name, separator, _ = public[:100].partition(":") if isinstance(public, str) else ("", "", "")
        self.cause = name if separator and name in _SAFE_RENDER_CAUSES else None


def _scene(measured):
    duration, first, rate = 450, 120, measured["sample_rate"]
    speech_frames = -(-measured["sample_count"] * 30 // rate)
    utterance = measured["speech"]["utterances"][0]
    first_end_frame = Fraction(utterance["end_sample"] * 30, rate)
    offsets = [int(first_end_frame * n / 4) for n in (1, 2, 3)]
    cuts = [0, *(first + offset for offset in offsets), duration]
    if len(set(cuts)) != len(cuts) or not 0 < offsets[0] or first + speech_frames >= duration:
        raise EvidenceError("CAPTION_FIXTURE_LENGTH")
    base = fixture_manifest(4)
    base["timeline"]["duration_frames"] = duration
    base["duration_policy"].update(target_frames=duration, minimum_frames=duration)
    for slot, shot, start, end in zip(base["timeline"]["video"], base["shots"], cuts[:-1], cuts[1:], strict=True):
        length = end - start
        slot.update(start_frame=start, duration_frames=length)
        shot["generation"]["duration_frames"] = max(90, -(-length // 30) * 30)
    audio = (("opening_silence", "silence", "", first), ("voice", "narration", TRANSCRIPT, speech_frames),
             ("ending_silence", "silence", "", duration - first - speech_frames))
    base["audio"], base["timeline"]["audio"] = [], []
    position = 0
    for identity, kind, text, frames in audio:
        base["audio"].append({"id": identity, "kind": kind, "text": text, "planned_duration_frames": frames,
                              "measured_duration_frames": None, "depends_on": []})
        base["timeline"]["audio"].append({"id": identity + "_placement", "audio_id": identity,
                                          "start_frame": position, "duration_frames": frames, "source_in_frame": 0})
        position += frames
    return base, cuts[1:-1]


def _copy_new(source, destination):
    with source.open("rb") as incoming, destination.open("xb") as output:
        shutil.copyfileobj(incoming, output)


def _json_new(output, value):
    with output.open("x", encoding="utf-8") as handle:
        handle.write(canonical(value) + "\n")


def build(expected_commit, output):
    source = {key: value for key, value in source_identity(expected_commit).items() if key != "components"}
    output = Path(output).absolute()
    if output.resolve() != output or output.is_relative_to(ROOT) or output.exists():
        raise EvidenceError("CAPTION_EVIDENCE_OUTPUT_NOT_NEW")
    scope = TrustedScope("offline_caption_fixture", "default")
    with TemporaryDirectory(prefix="v3-known-phrase-", dir=output.parent) as temporary:
        private = Path(temporary)
        workspace = Store(private / "workspace")
        store = V3Store(workspace, scope)
        assets = AssetStore(store)
        raw_path = private / "source.wav"
        measured = synthesize_pinned_fixture(compile_speech("voice", TRANSCRIPT), raw_path,
                                            audio_id="voice", text=TRANSCRIPT)
        manifest, cuts = _scene(measured)
        native = assets.ingest(raw_path, asset_id="voice", kind="audio", metadata=measured, provenance="synthetic_offline")
        compilation = compile_pinned_speech(canonical(manifest), capabilities=offline_profiles(), scope=scope,
                                            asset_bindings={"voice": native.revision_id}, caption_evidence=True)
        if not compilation.valid:
            raise EvidenceError("CAPTION_FIXTURE_COMPILE_FAILED")
        revision = compilation.revision
        run_id = store.create(revision, request_id="known-phrase-caption-fixture")
        worker = Worker(store, handlers=offline_handlers())
        for _ in range(len(manifest["shots"]) + len(manifest["audio"])):
            if not worker.tick(run_id):
                raise EvidenceError("CAPTION_FIXTURE_SOURCE_HOLD")
        if store.artifact_for_run(run_id, "_timeline") is not None:
            raise EvidenceError("CAPTION_FIXTURE_TIMELINE_ALREADY_EXISTS")
        workspace = Store(workspace.root, require_existing=True)
        store = V3Store(workspace, scope, initialize=False)
        assets = AssetStore(store)
        Worker(store, handlers=offline_handlers()).run_until_idle(run_id)
        state = store.get_run(run_id)
        if state["state"] != "review":
            raise FixtureRenderHold(state)
        if store.artifact_for_run(run_id, "voice") != native.revision_id:
            raise EvidenceError("CAPTION_FIXTURE_SOURCE_BINDING_CHANGED")
        known = {}
        for logical in ("_timeline", "_render", "_captions", "_verification"):
            asset = assets.get(store.artifact_for_run(run_id, logical))
            known[logical] = asset, assets.path(asset, verify=True)
        timeline = read_timeline(known["_timeline"][1])
        proof = known["_timeline"][0].metadata["pinned_caption_evidence"]
        report = json.loads(known["_verification"][1].read_bytes())
        session = ReviewService(store).create_session(run_id, {"request_id": "known-phrase-proof"})
        binding = session["binding"]
        cue = timeline["captions"][0] if timeline["captions"] else None
        if (cue is None or not all(Fraction(cue["start_ms"]) < Fraction(frame * 1000, 30) < cue["end_ms"] for frame in cuts)
                or not binding["caption_evidence_available"] or proof["coverage"] != "complete"
                or report["pinned_audio_timing"]["status"] != "sampled_waveform_verified"
                or report["caption_delivery"] != binding["caption_delivery"]):
            raise EvidenceError("CAPTION_FIXTURE_EVIDENCE_INCOMPLETE")
        with store.tx(False) as cx:
            if cx.execute("SELECT count(*) FROM budget_records").fetchone()[0] != 0:
                raise EvidenceError("CAPTION_FIXTURE_ACCOUNTING_CHANGED")
        output.mkdir(mode=0o700)
        for logical, name in (("_render", "export.mp4"), ("_captions", "captions.vtt"),
                              ("_timeline", "timeline.json"), ("_verification", "verification.json")):
            _copy_new(known[logical][1], output / name)
        _copy_new(assets.path(native, verify=True), output / "original.wav")
        _json_new(output / "manifest.json", manifest)
        _json_new(output / "caption-evidence.json", proof)
        files = {file.name: {"sha256": sha256_file(file), "size_bytes": file.stat().st_size} for file in output.iterdir()}
        _json_new(output / "listen-and-verify.json", {"source": source, "files": files, "transcript": TRANSCRIPT,
            "expected_first_word": EXPECTED_FIRST_WORD, "expected_final_word": EXPECTED_FINAL_WORD,
            "audible_word_review": "not_assessed", "word_alignment": False,
            "note": "Listen to the raw WAV and MP4; verify first and last words and sidecar timing manually.",
            "technical_status": report["technical_status"], "proof_digest": proof["report_sha256"],
            "provider_calls": 0, "production_qualified": False})
    return source


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--expected-commit", required=True)
    args.add_argument("--output", type=Path, required=True)
    values = args.parse_args()

    def block_network(event, _args):
        if event.startswith("socket."):
            raise EvidenceError("CAPTION_FIXTURE_NETWORK_DENIED")

    sys.addaudithook(block_network)
    try:
        source = build(values.expected_commit, values.output)
    except (EvidenceError, MediaError, ReviewError, Conflict, OSError, KeyError, ValueError) as error:
        hold = {"outcome": "hold", "code": error.code if isinstance(error, (MediaError, ReviewError))
                else str(error) if isinstance(error, EvidenceError) else "CAPTION_FIXTURE_UNAVAILABLE"}
        if isinstance(error, FixtureRenderHold) and error.cause is not None:
            hold["fixture_cause"] = error.cause
        print(json.dumps(hold))
        return 2
    print(json.dumps({"outcome": "retained", "commit": source["commit"], "tree": source["tree"],
                      "audible_word_review": "not_assessed", "provider_calls": 0, "production_qualified": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Render synthetic moving-media evidence through the real durable V3 worker.

Example: python tools/v3_render_fixture.py --shots 7 --output /tmp/v3-seven
All media is local synthetic evidence; this is not an AI/provider quality demo.
"""
from __future__ import annotations

import argparse
import copy
from fractions import Fraction
import json
import math
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import TrustedScope, compile_execution
from cutline.v3.registry import offline_profiles
from cutline.v3.media_probe import MediaError, canonical, publish_new
from cutline.v3.render import offline_handlers
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker


SCRIPT = ("The light moves across the room while the curtain follows the breeze. "
          "A visitor pauses beside the window, then walks toward the open doorway. "
          "The camera follows the movement into the hall and returns to the window. "
          "This synthetic software test does not prove the quality of generated video.")
CAPABILITIES = offline_profiles()


def fixture_manifest(count, *, speech_metadata=None, minimum_frames=None):
    lengths = {2: [270, 450], 4: [90, 90, 150, 390], 7: [90, 90, 90, 90, 90, 120, 150]}[count]
    base = json.loads((Path(__file__).resolve().parents[1] / "tests/fixtures/v3_manifest/2_shots.json").read_text())
    template = copy.deepcopy(base["shots"][0])
    base.update(revision_id=f"motion_fixture_{count}", entities=[], events=[], scenes=[], shots=[])
    base["duration_policy"] = {"minimum_frames": minimum_frames, "target_frames": 720, "maximum_frames": 1800}
    base["timeline"]["duration_frames"] = 720
    base["timeline"]["video"] = []
    cursor = 0
    for index, frames in enumerate(lengths):
        event, shot_id = f"event_{index}", f"shot_{index}"
        base["events"].append({"id": event, "description": f"Measure moving pattern section {index + 1} at its distinct edit position.", "repeat_of": None, "repeat_reason": None})
        shot = copy.deepcopy(template)
        shot.update(id=shot_id, scene_id="scene_0", event_ids=[event], entity_states=[],
            purpose=f"Exercise unequal coverage section {index + 1} in a synthetic motion fixture.",
            prompt=f"Moving calibration pattern {index + 1}; this describes software evidence, not a generated story scene.")
        shot["generation"]["duration_frames"] = frames
        base["shots"].append(shot)
        base["timeline"]["video"].append({"id": f"video_{index}", "shot_id": shot_id, "start_frame": cursor, "duration_frames": frames, "source_in_frame": 0})
        cursor += frames
    base["scenes"] = [{"id": "scene_0", "event_ids": [event["id"] for event in base["events"]],
        "description": "A synthetic moving calibration test bed, with editorial cuts that test placement timing rather than scene quality."}]
    base["audio"], base["timeline"]["audio"] = [], []
    voice_frames = 0 if speech_metadata is None else math.ceil(Fraction(speech_metadata["sample_count"] * 30, speech_metadata["sample_rate"]))
    if voice_frames:
        if voice_frames >= 720:
            raise MediaError("FIXTURE_SPEECH_LENGTH", "The fixture speech does not leave its planned quiet ending.")
        base["audio"].append({"id": "voice", "kind": "narration", "text": SCRIPT, "planned_duration_frames": voice_frames, "measured_duration_frames": None, "depends_on": []})
        base["timeline"]["audio"].append({"id": "voice_placement", "audio_id": "voice", "start_frame": 0, "duration_frames": voice_frames, "source_in_frame": 0})
    base["audio"].append({"id": "quiet", "kind": "silence", "text": "", "planned_duration_frames": 720 - voice_frames, "measured_duration_frames": None, "depends_on": []})
    base["timeline"]["audio"].append({"id": "quiet_placement", "audio_id": "quiet", "start_frame": voice_frames, "duration_frames": 720 - voice_frames, "source_in_frame": 0})
    return base


def run_fixture(directory, *, count=7, silent=False):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    measured = None
    if not silent:
        # A local planning measurement, not a fabricated TTS estimate. The real
        # audio worker then synthesizes/persists its own pinned primary artifact.
        with tempfile.TemporaryDirectory(prefix="planning-", dir=directory) as temporary:
            measured = synthesize_offline(SCRIPT, Path(temporary) / "speech.wav")
    manifest = fixture_manifest(count, speech_metadata=measured, minimum_frames=None if count == 2 else 450)
    scope = TrustedScope("offline_fixture", "default")
    store = V3Store(Store(directory / "workspace"), scope)
    compilation = compile_execution(canonical(manifest), capabilities=CAPABILITIES, scope=scope)
    if not compilation.valid:
        raise MediaError("FIXTURE_COMPILATION", "The synthetic fixture could not compile into an execution graph.")
    run_id = store.create(compilation.revision, request_id=f"motion-{count}")
    worker = Worker(store, handlers=offline_handlers())
    worker.run_until_idle(run_id)
    run = store.get_run(run_id)
    (directory / "run.json").write_text(json.dumps(run, indent=2) + "\n")
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    if run["state"] != "review":
        raise MediaError("FIXTURE_HELD", "The offline worker held the fixture; inspect its redacted run report.")
    assets = AssetStore(store)
    for logical, name in (("_render", "export.mp4"), ("_timeline", "timeline.json"), ("_captions", "captions.vtt"), ("_verification", "verification.json")):
        revision = store.artifact_for_run(run_id, logical)
        publish_new(assets.path(assets.get(revision), verify=True), directory / name)
    return {"run_id": run_id, "state": run["state"], "shots": count, "duration_frames": 720,
        "provenance": "synthetic_offline", "production_qualified": False, "provider_dispatch_authorized": False,
        "export": str(directory / "export.mp4"), "evidence": str(directory / "verification.json")}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shots", type=int, choices=(2, 4, 7), default=7)
    parser.add_argument("--silent", action="store_true")
    parser.add_argument("--output", type=Path, required=True, help="New local evidence directory")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(run_fixture(args.output, count=args.shots, silent=args.silent), indent=2))
        return 0
    except MediaError as error:
        print(json.dumps({"outcome": "hold", "issue": error.to_dict(), "production_qualified": False}))
        return 2
    except OSError:
        print(json.dumps({"outcome": "hold", "code": "LOCAL_OUTPUT_UNAVAILABLE", "production_qualified": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""Versioned local timing fixtures and explicit edit decisions, never a planner.

The fixed cuts in this file are authored software-test inputs. The service does
not use them as a runtime template or choose a count from a duration. All input
speech is generated locally and retained at its original rate.
"""
import copy
import json
from pathlib import Path

from tools.v3_render_fixture import SCRIPT, fixture_manifest


FIXTURE_VERSION = "measured-editorial-fixtures-1"
FLOOR_SCRIPT = (SCRIPT + " A second visitor follows the same route, pausing to observe the curtain."
    " The light now reaches the doorway as the camera crosses the hall again."
    " The camera returns slowly to show the window and doorway in the same view."
    " The original recorded narration remains complete at its natural measured rate."
    " At the window, the visitors watch the changing light before continuing their walk."
    " The camera stays with the movement until the second visitor reaches the doorway."
    " The curtain remains in view as both visitors leave the room.")


def corpus():
    root = Path(__file__).resolve().parents[1]
    cases = json.loads((root / "tests/fixtures/v3_director/corpus.json").read_text())
    edits = json.loads((root / "tests/fixtures/v3_director/measured_editorial_edits.json").read_text())
    return cases, edits


def floor_manifest():
    """45-second draft, original source headroom and about 48 seconds of speech."""
    cases, _ = corpus()
    manifest = copy.deepcopy(next(c for c in cases["cases"] if c["id"] == "documentary_workshop_45")["candidate"]["manifest"])
    manifest["revision_id"] = "measured_floor_fixture_1"
    manifest["duration_policy"] = {"minimum_frames": 1350, "target_frames": 1350, "maximum_frames": 1800}
    manifest["audio"][0]["text"] = FLOOR_SCRIPT
    manifest["audio"][0]["planned_duration_frames"] = 1170
    # The existing five source takes each have motion beyond the draft trim.
    for shot in manifest["shots"]:
        shot["generation"]["duration_frames"] = 450
        shot["prompt"] = "Moving software calibration section for " + shot["id"] + "; no AI scene quality is represented."
    return manifest


def two_voices_manifest():
    """Two whole takes within one long visual source, with declared quiet gaps."""
    manifest = fixture_manifest(2)
    manifest["revision_id"] = "two_voices_long_take_1"
    manifest["duration_policy"]["target_frames"] = 900
    manifest["timeline"]["duration_frames"] = 900
    for index, shot in enumerate(manifest["shots"]):
        shot["generation"]["duration_frames"] = 450
        manifest["timeline"]["video"][index].update(start_frame=index * 450, duration_frames=450)
    manifest["audio"], manifest["timeline"]["audio"] = [], []
    cursor = 0
    for name, text, frames in (("leading", "", 60),
            ("voice_a", "The light moves across the room while the curtain follows the breeze.", 240),
            ("between", "", 30),
            ("voice_b", "A visitor pauses beside the window, then walks toward the open doorway.", 240),
            ("quiet", "", 330)):
        manifest["audio"].append({"id": name, "kind": "narration" if text else "silence", "text": text,
                                 "planned_duration_frames": frames, "measured_duration_frames": None, "depends_on": []})
        manifest["timeline"]["audio"].append({"id": "placement_" + name, "audio_id": name,
            "start_frame": cursor, "duration_frames": frames, "source_in_frame": 0})
        cursor += frames
    return manifest


def decisions(manifest, execution_digest, lengths, *, request_id="explicit-timing", reason=None):
    """Serialize supplied named edit decisions; no inferred shot count/pacing."""
    if len(lengths) != len(manifest["timeline"]["video"]):
        raise ValueError("Supply a deliberate duration for every existing video placement.")
    reason = reason or "Retain these explicitly selected moving-source trims around the measured original-rate narration and declared silence."
    definitions = {a["id"]: a for a in manifest["audio"]}
    return {"request_id": request_id, "parent_execution_digest": execution_digest, "reason": reason,
        "video": [{"placement_id": e["id"], "duration_frames": frames, "source_in_frame": e["source_in_frame"],
                   "reason": reason} for e, frames in zip(manifest["timeline"]["video"], lengths)],
        "silence": [{"placement_id": e["id"], "duration_frames": e["duration_frames"],
                     "reason": "Retain the original explicitly declared silent observation without adding filler."}
                    for e in manifest["timeline"]["audio"] if definitions[e["audio_id"]]["kind"] == "silence"]}

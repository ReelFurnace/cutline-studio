"""Browser-only calibration source shared with the hosted PCM regression."""
from test_v3_render_quiet_joins import OrdinaryQuietJoinRender
from tools.v3_render_fixture import fixture_manifest


def seed_manifest(root, assets):
    manifest = fixture_manifest(2)
    manifest["duration_policy"]["target_frames"] = 450
    manifest["timeline"]["duration_frames"] = 450
    for i, frames in enumerate((180, 270)):
        manifest["shots"][i]["generation"]["duration_frames"] = frames
        manifest["timeline"]["video"][i].update(start_frame=0 if i == 0 else 180,
                                                 duration_frames=frames)
    result = {}
    for i, (name, words, rate, channels) in enumerate((("opening", "Opening calibration.", 24000, 1),
            ("closing", "Closing calibration.", 48000, 2))):
        result[name] = OrdinaryQuietJoinRender.source_take(root, assets, name, words, rate=rate,
                                                           channels=channels, opening=i == 0)
        manifest["audio"].insert(i, {"id": name, "kind": "narration", "text": words,
            "planned_duration_frames": 120, "measured_duration_frames": None, "depends_on": []})
        manifest["timeline"]["audio"].insert(i, {"id": name + "_placement", "audio_id": name,
            "start_frame": i * 120, "duration_frames": 120, "source_in_frame": 0})
    manifest["audio"][-1]["planned_duration_frames"] = 210
    manifest["timeline"]["audio"][-1].update(start_frame=240, duration_frames=210)
    return manifest, result

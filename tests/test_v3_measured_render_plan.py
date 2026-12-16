"""Pure offline planner vectors; fixture DTOs do not establish media authenticity."""
from dataclasses import replace
import hashlib
import unittest

from cutline.v3.execution import canonical
from cutline.v3.measured_edit import REQUEST_SCHEMA, SCHEMA as EDIT_SCHEMA, MeasuredEdit
from cutline.v3.measured_render_plan import PROFILE, SCHEMA, plan_measured_render
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError


def _sealed(data):
    raw = canonical(data)
    return MeasuredEdit(raw, hashlib.sha256(raw.encode()).hexdigest())


def _fixture(intervals, *, with_voice=True, alias=False):
    """An exact measured-edit shape without probing, creating, or reading a file."""
    capacities = {"width": 720, "height": 1280, "fps_num": 24, "fps_den": 1,
                  "frame_count": 360, "duration_num": 15, "duration_den": 1,
                  "codec": "h264", "native_audio_streams": 0, "decode_complete": True}
    video, audio, sources, sizes = [], [], {}, {}
    request = {"schema_version": REQUEST_SCHEMA, "duration": {"minimum_frames": 450, "target_frames": 450,
               "maximum_frames": None}, "video": [], "audio": [], "sources": {}, "caption_run_id": None}

    def add_source(index, logical, kind, metadata, size):
        pin = {"revision_id": "asset_" + f"{index:032x}", "sha256": f"{index:064x}"}
        request["sources"][logical] = pin
        sources[logical] = {**pin, "kind": kind, "provenance": "synthetic_offline", "measurements": metadata}
        sizes[pin["revision_id"]] = size
        return pin["revision_id"]

    for index, (start, end, overlap) in enumerate(intervals):
        name = f"take_{index}"
        source = add_source(0 if alias else index, name, "video", dict(capacities), 1_000_000)
        placement = {"id": f"clip_{index}", "source_id": name, "source_in_frame": 3 + index * 4,
                     "start_frame": start, "end_frame": end, "purpose": "Cutline fixture; not an FFmpeg input.",
                     "transition": {"kind": "crossfade" if overlap else "cut", "frames": overlap},
                     "repeat_of": "clip_0" if index and alias else None}
        request["video"].append(placement)
        video.append({**placement, "asset_revision_id": source,
                      "source_out_frame": placement["source_in_frame"] + end - start})

    def add_audio(key, start, end, source=None):
        silence = source is None
        entry = {"id": key, "kind": "silence" if silence else "narration", "source_id": source,
                 "start_frame": start, "end_frame": end, "purpose": "Independent sound timeline.", "repeat_of": None}
        request["audio"].append(entry)
        m = {} if silence else sources[source]["measurements"]
        audio.append({**entry, "asset_revision_id": None if silence else sources[source]["revision_id"],
                      "source_in_sample": None if silence else 0, "source_out_sample": m.get("sample_count"),
                      "sample_count": m.get("sample_count"), "sample_rate": m.get("sample_rate")})

    finish = intervals[-1][1]
    if with_voice:
        add_source(100, "voice", "audio", {"sample_count": 39600, "sample_rate": 16000, "channels": 1,
                                         "sample_width": 2, "decode_complete": True, "nonzero_samples": 20000,
                                         "clipped_samples": 0}, 79244)
        add_audio("head", 0, 100)
        add_audio("voice_at_frame_100", 100, 175, "voice")
        add_audio("tail", 175, finish)
    else:
        add_audio("quiet", 0, finish)
    data = {"schema_version": EDIT_SCHEMA, "timebase": {"video": [1, 30], "audio": "native_samples",
            "captions": "milliseconds"}, "scope": {"account_id": "fixture", "workspace_id": "default"},
            "request": request, "duration_frames": finish, "target_delta_frames": finish - 450,
            "visual_source_audio": "discard", "audio_policy": "external_narration" if with_voice else "fully_silent",
            "sources": sources, "video": video, "audio": audio, "captions": {"status": "not_assessed"},
            "diagnostics": [], "provider_dispatch_authorized": False, "production_qualified": False}
    return _sealed(data), sizes


CUT = [(0, 230, 0), (230, 450, 0)]
FADES = [(0, 120, 0), (110, 220, 10), (220, 300, 0), (286, 385, 14), (385, 450, 0)]


class MeasuredRenderPlanTests(unittest.TestCase):
    def assert_hold(self, code, edit, sizes, limits=DEFAULT_LIMITS):
        with self.assertRaises(MediaError) as caught:
            plan_measured_render(edit, revision_sizes=sizes, limits=limits)
        self.assertEqual(caught.exception.code, code)

    def test_pathless_cut_plan_is_deterministic_on_the_pinned_edit(self):
        edit, sizes = _fixture(CUT)
        plan = plan_measured_render(edit, revision_sizes=sizes)
        self.assertEqual(plan, plan_measured_render(edit, revision_sizes=dict(reversed(tuple(sizes.items())))))
        data = plan.to_dict()
        self.assertEqual((data["schema_version"], data["profile"], data["measured_edit_sha256"]),
                         (SCHEMA, PROFILE, edit.digest))
        self.assertEqual(data["output"]["duration_frames"], 450)
        self.assertEqual(data["output"]["planned_audio_samples"], 720000)
        self.assertEqual([row["source_frames_at_output_rate"] for row in data["normalize"]], [[3, 233], [7, 227]])
        self.assertEqual([row["expected_frames"] for row in data["normalize"]], [230, 220])
        self.assertEqual(data["joins"], [{"kind": "cut", "input_slot": 1, "boundary_frame": 230,
                                         "overlap_frames": 0, "expected_composite_end_frame": 450}])
        self.assertEqual(data["command_policy"]["extra_filters_to_preflight"], [])
        self.assertFalse(data["command_policy"]["shell"] or data["command_policy"]["overwrite"])
        self.assertFalse(data["provider_dispatch_authorized"] or data["production_qualified"])
        self.assertNotIn("Cutline fixture;", canonical(data))
        self.assertEqual(hashlib.sha256(canonical(data).encode()).hexdigest(), plan.digest)

    def test_two_declared_crossfades_do_not_change_independent_audio_inputs(self):
        edit, sizes = _fixture(FADES)
        data = plan_measured_render(edit, revision_sizes=sizes).to_dict()
        self.assertEqual([i["expected_frames"] for i in data["normalize"]], [120, 110, 80, 99, 65])
        self.assertEqual([j["boundary_frame"] for j in data["joins"]], [110, 220, 286, 385])
        self.assertEqual([j["overlap_frames"] for j in data["joins"]], [10, 0, 14, 0])
        self.assertEqual([j["expected_composite_end_frame"] for j in data["joins"]], [220, 300, 385, 450])
        self.assertEqual(sum(i["expected_frames"] for i in data["normalize"])
                         - sum(j["overlap_frames"] for j in data["joins"]), 450)
        self.assertEqual(data["command_policy"]["extra_filters_to_preflight"], ["xfade"])
        self.assertEqual([a["program_samples"] for a in data["audio"]], [[0, 160000], [160000, 280000], [280000, 720000]])
        self.assertEqual(data["audio"][1]["native_samples_and_rate"], [0, 39600, 16000])
        self.assertEqual(data["audio"][1]["rounding_seconds"], [1, 40])
        self.assertEqual([a["source_slot"] for a in data["audio"] if a["kind"] == "silence"], [None, None])
        self.assertEqual(len(data["resources"]["stages_bytes"]["composite_buffers"]), 2)
        self.assertEqual(data["resources"]["stages_bytes"]["resampled_pcm"], 120000 * 4 + 16384)
        self.assertEqual(data["resources"]["minimum_free_bytes"],
                         DEFAULT_LIMITS.min_free_bytes + data["resources"]["reserved_scratch_bytes"])

    def test_aliases_reserve_one_retained_snapshot_without_merging_placements(self):
        edit, sizes = _fixture(CUT, alias=True, with_voice=False)
        data = plan_measured_render(edit, revision_sizes=sizes).to_dict()
        self.assertEqual(len(data["source_slots"]), 1)
        self.assertEqual([p["source_slot"] for p in data["normalize"]], [0, 0])
        self.assertEqual(data["resources"]["stages_bytes"]["source_snapshots"], 1000000)
        self.assertEqual(data["audio"][0]["program_samples"], [0, 720000])
        mismatched = edit.to_dict()
        mismatched["sources"]["take_1"]["measurements"]["native_audio_streams"] = 1
        self.assert_hold("RENDER_PLAN_SOURCE", _sealed(mismatched), sizes)

    def test_resource_envelope_cannot_expand_and_smaller_limits_are_respected(self):
        edit, sizes = _fixture(FADES)
        self.assert_hold("RENDER_PLAN_RESOURCE", edit, sizes, replace(DEFAULT_LIMITS, max_process_seconds=181))
        self.assert_hold("RENDER_PLAN_RESOURCE", edit, sizes, replace(DEFAULT_LIMITS, min_free_bytes=1))
        data = plan_measured_render(edit, revision_sizes=sizes,
                                    limits=replace(DEFAULT_LIMITS, max_process_seconds=7, max_operation_seconds=19)).to_dict()
        self.assertEqual(data["resources"]["operation_timeout_seconds"], 19)
        self.assertEqual({p["timeout_seconds"] for p in data["normalize"]}, {7})
        self.assert_hold("RENDER_PLAN_RESOURCE", edit, sizes, replace(DEFAULT_LIMITS, max_temporary_bytes=10_000_000))
        self.assert_hold("RENDER_PLAN_PROFILE", edit, sizes, replace(DEFAULT_LIMITS, max_frames=449))
        big = {revision: 50_000_000 if i < 5 else size for i, (revision, size) in enumerate(sizes.items())}
        self.assert_hold("RENDER_PLAN_RESOURCE", edit, {key: min(size * 2, 100_000_000) for key, size in big.items()})

    def test_stale_or_unmatched_measured_input_and_mutated_trims_hold(self):
        edit, sizes = _fixture(CUT)
        self.assert_hold("RENDER_PLAN_EDIT", replace(edit, digest="f" * 64), sizes)
        stale = edit.to_dict()
        stale["video"][0]["source_out_frame"] += 1
        self.assert_hold("RENDER_PLAN_EDIT", _sealed(stale), sizes)
        stale = edit.to_dict()
        stale["audio"][1]["source_out_sample"] -= 1
        self.assert_hold("RENDER_PLAN_EDIT", _sealed(stale), sizes)
        missing = dict(sizes)
        del missing[sorted(missing)[0]]
        self.assert_hold("RENDER_PLAN_SOURCE", edit, missing)
        self.assert_hold("RENDER_PLAN_SOURCE", edit, {**sizes, "asset_" + "f" * 32: 1000000})

    def test_long_edit_is_not_silently_trimmed_to_existing_render_profile(self):
        edit, sizes = _fixture([(0, 360, 0), (360, 720, 0), (720, 1080, 0), (1080, 1440, 0), (1440, 1801, 0)])
        self.assert_hold("RENDER_PLAN_PROFILE", edit, sizes)

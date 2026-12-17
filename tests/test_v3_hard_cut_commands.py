"""Pure argv shape/authority checks; no command invocation or media evidence."""
from dataclasses import replace
import unittest

from cutline.v3.hard_cut_commands import COMMAND_PROFILE, plan_hard_cuts
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError
from cutline.v3.measured_render_plan import plan_measured_render
from test_v3_measured_render_plan import FADES, _fixture, _sealed


class HardCutCommandTests(unittest.TestCase):
    def test_two_and_five_hard_cuts_keep_one_absolute_voice_clock(self):
        two = [(0, 125, 0), (125, 450, 0)]
        five = [(0, 111, 0), (111, 131, 0), (131, 156, 0), (156, 299, 0), (299, 450, 0)]
        for spans, cuts in ((two, 1), (five, 3)):
            with self.subTest(placements=len(spans)):
                edit, sizes = _fixture(spans)
                plan = plan_hard_cuts(edit, revision_sizes=sizes)
                again = plan_hard_cuts(edit, revision_sizes=dict(reversed(tuple(sizes.items()))))
                self.assertEqual((plan, plan.sha256), (again, again.sha256))
                self.assertEqual(plan.profile, COMMAND_PROFILE)
                self.assertEqual(plan.planned_audio_samples, 720000)
                self.assertGreaterEqual(plan.mix_output_limit_bytes, 720000 * 4)
                self.assertEqual(plan.verification_pcm_limit_bytes - plan.mix_output_limit_bytes, 1024 * 4)
                silence, speech, tail = plan.mix_windows
                self.assertEqual(tuple(x.kind for x in plan.mix_windows), ("silence", "narration", "silence"))
                self.assertEqual(tuple(x.program_samples for x in plan.mix_windows),
                                 ((0, 160000), (160000, 280000), (280000, 720000)))
                self.assertEqual(speech.native_samples_and_rate, (0, 39600, 16000))
                self.assertTrue(speech.snapshot_name.endswith(".wav"))
                self.assertIsNone(silence.snapshot_name)
                self.assertIsNone(tail.snapshot_name)
                self.assertEqual(sum(100 < start < 175 for start, _, _ in spans), cuts)
                self.assertEqual(sum(x.expected_video_frames for x in plan.normalize), 450)
                self.assertEqual(plan.mux.expected_video_frames, 450)
                args = plan.mux.argv
                self.assertIn(f"{len(spans)}:a:0", args)
                self.assertEqual(args.count(plan.mix_output_name), 1)
                graph = args[args.index("-filter_complex") + 1]
                self.assertIn(f"concat=n={len(spans)}:v=1:a=0,settb=1/30,setpts=N[outv]", graph)
                self.assertIn("1:30", args)
                self.assertNotIn("-movie_timescale", args)
                self.assertNotIn("-shortest", args)
                self.assertNotIn("-t", args)
                self.assertNotIn("-frames:v", args)
                for i, command in enumerate(plan.normalize):
                    self.assertEqual(command.output_name, f"normalized_{i:03d}.mp4")
                    self.assertIn("-an", command.argv)
                    self.assertIn(command.output_name, args)
                    start, end, _ = spans[i]
                    offset = 3 + i * 4
                    self.assertIn(f"trim=start_frame={offset}:end_frame={offset + end - start}",
                                  command.argv[command.argv.index("-vf") + 1])

    def test_literal_slots_no_pass_through_editor_text_and_tight_stage_limits(self):
        edit, sizes = _fixture([(0, 125, 0), (125, 450, 0)])
        changed = edit.to_dict()
        changed["video"][0]["purpose"] = changed["request"]["video"][0]["purpose"] = "Literal % text"
        res = plan_hard_cuts(_sealed(changed), revision_sizes=sizes,
                            limits=replace(DEFAULT_LIMITS, threads=1, max_process_seconds=7, max_operation_seconds=19))
        self.assertEqual(res.operation_timeout_seconds, 19)
        for command in (*res.normalize, res.mux):
            args = command.argv
            self.assertEqual(command.timeout_seconds, 7)
            self.assertLessEqual(command.file_limit_bytes, DEFAULT_LIMITS.max_input_bytes)
            self.assertIn("-nostdin", args)
            self.assertIn("-n", args)
            self.assertNotIn("-y", args)
            self.assertNotIn("pipe", args)
            self.assertNotIn("Literal", " ".join(args))
            self.assertTrue(all(args[i+1] == "file" for i, s in enumerate(args) if s == "-protocol_whitelist"))
            self.assertTrue(all(args[i+1] == "0" for i, s in enumerate(args) if s in ("-enable_drefs", "-use_absolute_path")))

    def test_reject_adjacent_overlap_and_unsupported_input_counts(self):
        one = [(0, 450, 0)]
        six = [(0, 75, 0), (75, 150, 0), (150, 225, 0), (225, 300, 0), (300, 375, 0), (375, 450, 0)]
        for spans in (FADES, one, six):
            with self.subTest(spans=spans):
                edit, sizes = _fixture(spans)
                if spans == one:
                    # A full 450-frame placement in a 15-second source can
                    # consume [0,450), not the fixture's normal [3,453).
                    data = edit.to_dict()
                    data["request"]["video"][0]["source_in_frame"] = 0
                    data["video"][0].update(source_in_frame=0, source_out_frame=450)
                    edit = _sealed(data)
                # Prove each witness reaches the narrowed profile boundary,
                # rather than failing the measured edit/trim preconditions.
                upstream = plan_measured_render(edit, revision_sizes=sizes).to_dict()
                self.assertEqual(len(upstream["normalize"]), len(spans))
                self.assertEqual(upstream["output"]["duration_frames"], 450)
                if spans == one:
                    self.assertEqual(upstream["normalize"][0]["source_frames_at_output_rate"], [0, 450])
                with self.assertRaises(MediaError) as e:
                    plan_hard_cuts(edit, revision_sizes=sizes)
                self.assertEqual(e.exception.code, "HARD_CUT_PROFILE")

    def test_invalid_single_placement_trim_keeps_upstream_hold(self):
        # The same placement count but the normal fixture's nonzero offset;
        # this would outlive the exact measured 15-second source by 3 frames.
        edit, sizes = _fixture([(0, 450, 0)])
        self.assertEqual(edit.to_dict()["video"][0]["source_in_frame"], 3)
        self.assertEqual(edit.to_dict()["video"][0]["source_out_frame"], 453)
        for plan in (plan_measured_render, plan_hard_cuts):
            with self.subTest(planner=plan.__name__), self.assertRaises(MediaError) as e:
                plan(edit, revision_sizes=sizes)
            self.assertEqual(e.exception.code, "RENDER_PLAN_EDIT")
            self.assertEqual(e.exception.message, "A normalized trim exceeds its measured source.")

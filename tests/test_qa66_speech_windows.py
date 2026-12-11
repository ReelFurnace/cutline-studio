"""Deterministic collector criteria, not native speech evidence."""
from array import array
from io import BytesIO
import unittest
from unittest.mock import patch

from tools import qa66_speech_probe as probe


class SpeechWindowTests(unittest.TestCase):
    def test_arm_requires_new_contiguous_quiet_frames(self):
        earlier = bytes(64000)
        self.assertIsNone(probe.fresh_quiet_end(BytesIO(earlier), len(earlier)))
        self.assertIsNone(probe.fresh_quiet_end(BytesIO(earlier+bytes(39998)), len(earlier)))
        self.assertIsNone(probe.fresh_quiet_end(BytesIO(earlier+bytes(40001)), len(earlier)))
        expect = len(earlier)+40000
        self.assertEqual(probe.fresh_quiet_end(BytesIO(earlier+bytes(40000)),len(earlier)), expect)

    def test_noise_at_threshold_keeps_arms_closed(self):
        before = array("h", [0])*20000
        for signal in (80, -80):
            before[-1] = signal
            self.assertIsNone(probe.fresh_quiet_end(BytesIO(before.tobytes()),0))
        before[-1] = -79
        self.assertEqual(probe.fresh_quiet_end(BytesIO(before.tobytes()),0),40000)

    def test_final_quiet_must_advance_after_match(self):
        prefix = array("h",[200])*16001 + array("h",[0])*16001
        self.assertFalse(probe.complete_tail(prefix,len(prefix),20))  # stopped before fresh tail
        fresh = prefix+array("h",[0])*16000
        self.assertFalse(probe.complete_tail(fresh,len(prefix),1.249))
        self.assertTrue(probe.complete_tail(fresh,len(prefix),1.25))
        fresh[-1] = 80
        self.assertFalse(probe.complete_tail(fresh,len(prefix),100))

    def test_quiet_final_tail_is_not_evidence_of_spoken_words(self):
        self.assertFalse(probe.complete_tail(array("h",[0])*48000,20000,100))

    def test_failed_setup_never_calls_confirmation(self):
        calls = []
        def fail(out,label,required,trigger,*args,**kw):
            calls.append(label)
            self.assertTrue(kw["control"])
            raise RuntimeError("setup failed")
        with patch.object(probe,"capture",fail), self.assertRaisesRegex(RuntimeError,"setup failed"):
            probe.settings_windows("private","clips",lambda:None,lambda:self.fail("confirmed"),dict,dict,{},0)
        self.assertEqual(calls,["settings-confirm-focus"])

    def test_setup_and_terminal_have_independent_captures_and_no_retry(self):
        events = []
        def capture(out,label,required,trigger,env,sink,*,gui,control=False):
            events.append((out,label,required,control,gui()))
            trigger()
            if not control:
                raise RuntimeError("no terminal speech")
        with patch.object(probe,"capture",capture), self.assertRaisesRegex(RuntimeError,"no terminal speech"):
            probe.settings_windows("private","clips",lambda:events.append("prepare"),lambda:events.append("confirm"),
                                   lambda:{"focus_expected":True},lambda:{"dom_expected":True},{},0)
        self.assertEqual(events,[("private","settings-confirm-focus",["Remove key"],True,{"focus_expected":True}),
                                 "prepare",("clips","key-removal-live",["Gemini key removed"],False,{"dom_expected":True}),
                                 "confirm"])


if __name__ == "__main__":
    unittest.main()

"""Synthetic-only checks of the terminal Settings prompt. No enrollment."""
from contextlib import redirect_stderr, redirect_stdout
import getpass
from io import StringIO
import unittest
from unittest.mock import patch
import warnings

from tools.isolated_settings import _read_override


class OverridePromptTests(unittest.TestCase):
    def read(self, result):
        output = StringIO()
        try:
            with redirect_stderr(output), redirect_stdout(output), patch(
                    "getpass.getpass", side_effect=result if callable(result) else lambda _: result):
                return _read_override()
        finally:
            self.assertEqual(output.getvalue(), "")

    def test_matches_settings_and_browser_trim(self):
        for fake in ("mock-override-for-tests", "mock_key_" + "a"*247, "AQ." + "a"*20, "AQ." + "Z"*509):
            self.assertEqual(self.read(fake), fake)
            self.assertEqual(self.read("\ufeff \t" + fake + "\u00a0 "), fake)

    def test_fixed_empty_and_format_messages(self):
        for fake in ("", " \t\ufeff", "\u2028\u3000"):
            with self.assertRaisesRegex(SystemExit, "^Empty input[.] No key saved[.]"):
                self.read(fake)
        for fake in ("bad.format", "mock.key_" + "a"*20, "mock_key_" + "a"*248, "mock-secret-not for use",
                     "AQ." + "a"*19, "AQ." + "a"*510, "AQ." + "a"*20 + ".x",
                     "AQ." + "a"*20 + "\r\nInjected: value",
                     "\x1cmock-secret-not-for-use", "mock-secret-not-for-use!"):
            with self.assertRaises(SystemExit) as result:
                self.read(fake)
            self.assertEqual(str(result.exception), "Settings rejected the key format. No key saved."
                             " Stop; keep both folders private. Do not retry in place.")

    def test_no_echo_fallback_or_exception_text(self):
        for warning, reason in ((True, "Hidden input unavailable"), (False, "Entry cancelled")):
            def unavailable(_):
                if warning:
                    warnings.warn("synthetic-private-detail", getpass.GetPassWarning)
                    self.fail("Never continue to an echoed prompt.")
                raise EOFError("synthetic-private-detail")
            with self.assertRaises(SystemExit) as result:
                self.read(unavailable)
            self.assertEqual(str(result.exception), reason + ". No key saved."
                             " Stop; keep both folders private. Do not retry in place.")

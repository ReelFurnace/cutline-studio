from contextlib import redirect_stderr
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from cutline.provider_settings import (
    DEFAULT_MODELS,
    ProviderSettingsError,
    install,
    load_for_run,
    pin_for_run,
    public_settings,
    save_settings,
)
from cutline import media
from cutline.db import Store
from cutline.engine import Engine
from cutline.providers import DefiniteRejection, Live, ProviderError, VIDEO_PROVIDER
from cutline.server import Studio, main


class ProviderSettingsTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.path = Path(self.root.name) / "test.sqlite3"
        self.cx = sqlite3.connect(self.path)
        self.addCleanup(self.cx.close)
        self.cx.row_factory = sqlite3.Row
        self.cx.execute("PRAGMA foreign_keys=ON")
        install(self.cx)
        self.env = {
            "CUTLINE_STORAGE_ENCRYPTION_KEY": Fernet.generate_key().decode(),
            "CUTLINE_GEMINI_KEY": "fake-Legacy-test-Key-Only-1234",
            "CUTLINE_ENABLE_LIVE": "1",
        }
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.key = "fake-New-test-Key-Only-1234567"
        self.other = "fake-Another-test-Key-Only-1234"

    def pins(self):
        version, models = pin_for_run(self.cx)
        return {"provider_key_version": version, "provider_models": models}

    def test_write_only_rotation_and_removal_keep_old_run_pins(self):
        self.assertEqual(public_settings(self.cx)["source"], "legacy")
        response = save_settings(self.cx, {"enabled": True, "key": self.key})
        self.assertTrue(response["configured"])
        self.assertTrue(response["ready"])
        self.assertEqual(response["models"], DEFAULT_MODELS)
        self.cx.commit()
        self.assertNotIn(self.key.encode(), self.path.read_bytes())
        self.assertNotIn(self.key, json.dumps(response))
        old = self.pins()
        save_settings(self.cx, {"enabled": True, "key": self.other})
        new = self.pins()
        self.assertNotEqual(old["provider_key_version"], new["provider_key_version"])
        self.assertEqual(load_for_run(self.cx, old), (self.key, DEFAULT_MODELS))
        self.assertEqual(load_for_run(self.cx, new), (self.other, DEFAULT_MODELS))
        state = save_settings(self.cx, {"enabled": False, "remove": True})
        self.assertFalse(state["configured"])
        self.assertFalse(state["ready"])
        self.assertEqual(state["source"], "workspace")
        with self.assertRaisesRegex(ProviderSettingsError, "Enable Gemini"):
            self.pins()
        self.assertEqual(load_for_run(self.cx, old)[0], self.key)
        self.assertEqual(load_for_run(self.cx, new)[0], self.other)

    def test_only_saved_workspace_key_gets_explicit_mask(self):
        self.assertIsNone(public_settings(self.cx,include_key_mask=True)["masked_key"])
        self.assertNotIn("masked_key",save_settings(self.cx,{"enabled":True,"key":self.key}))
        self.assertEqual(public_settings(self.cx,include_key_mask=True)["masked_key"],"****4567")
        self.assertNotIn("masked_key",public_settings(self.cx))
        save_settings(self.cx,{"enabled":False})
        self.assertEqual(public_settings(self.cx,include_key_mask=True)["masked_key"],"****4567")
        save_settings(self.cx,{"enabled":True,"key":self.other})
        self.assertEqual(public_settings(self.cx,include_key_mask=True)["masked_key"],"****1234")
        with patch.dict(os.environ,{"CUTLINE_STORAGE_ENCRYPTION_KEY":Fernet.generate_key().decode()}):
            self.assertIsNone(public_settings(self.cx,include_key_mask=True)["masked_key"])
        save_settings(self.cx,{"enabled":False,"remove":True})
        self.assertIsNone(public_settings(self.cx,include_key_mask=True)["masked_key"])

    def test_matching_env_pin_can_recover_after_workspace_key_cutover(self):
        legacy = self.pins()
        self.assertEqual(load_for_run(self.cx, legacy)[0], self.env["CUTLINE_GEMINI_KEY"])
        save_settings(self.cx, {"enabled": True, "key": self.key})
        self.assertEqual(load_for_run(self.cx, self.pins())[0], self.key)
        self.assertEqual(load_for_run(self.cx, legacy)[0], self.env["CUTLINE_GEMINI_KEY"])
        with patch.dict(os.environ, {"CUTLINE_GEMINI_KEY": self.other}):
            with self.assertRaisesRegex(ProviderSettingsError, "original key"):
                load_for_run(self.cx, legacy)
        with patch.dict(os.environ, {"CUTLINE_GEMINI_KEY": ""}):
            with self.assertRaisesRegex(ProviderSettingsError, "isn't available"):
                load_for_run(self.cx, legacy)
        with self.assertRaisesRegex(ProviderSettingsError, "no saved Gemini key"):
            load_for_run(self.cx, {})

    def test_paid_deployment_requires_owner_even_without_environment_key(self):
        os.environ.pop("CUTLINE_GEMINI_KEY")
        with patch("sys.argv", ["cutline"]), patch("cutline.server.os.umask"), patch(
            "cutline.server.Store", side_effect=AssertionError("do not open storage before validating auth"),
        ), redirect_stderr(StringIO()) as stderr:
            with self.assertRaises(SystemExit) as exit_info:
                main()
        self.assertEqual(exit_info.exception.code, 2)
        self.assertIn("CUTLINE_OWNER_PASSWORD", stderr.getvalue())

        store = Store(Path(self.root.name) / "owner")
        with store.tx() as cx:
            save_settings(cx, {"enabled": True, "key": self.key})
        studio = Studio(store, None)
        statuses = []
        studio({"REQUEST_METHOD":"GET","PATH_INFO":"/api/runs","wsgi.input":BytesIO()},
               lambda status, headers: statuses.append(status))
        self.assertEqual(statuses, ["401 Unauthorized"])

    def test_rejects_unpriced_models_and_unusable_storage_without_writing_state(self):
        with self.assertRaisesRegex(ProviderSettingsError, "supported Gemini models"):
            save_settings(self.cx, {"enabled": True, "key": self.key,
                                    "models": {**DEFAULT_MODELS, "video": "unpriced"}})
        self.assertIsNone(self.cx.execute("SELECT id FROM cutline_provider_versions").fetchone())
        with patch.dict(os.environ, {"CUTLINE_STORAGE_ENCRYPTION_KEY": "invalid"}):
            self.assertFalse(public_settings(self.cx)["encryption_available"])
            with self.assertRaisesRegex(ProviderSettingsError, "storage isn't configured"):
                save_settings(self.cx, {"enabled": True, "key": self.key})
        save_settings(self.cx, {"enabled": True, "key": self.key})
        run = self.pins()
        with patch.dict(os.environ, {"CUTLINE_STORAGE_ENCRYPTION_KEY": Fernet.generate_key().decode()}):
            self.assertFalse(public_settings(self.cx)["ready"])
            with self.assertRaisesRegex(ProviderSettingsError, "Restore its original storage key"):
                load_for_run(self.cx, run)
        self.assertFalse(Live(key=None).enabled)

    def test_real_worker_uses_pinned_creative_preferences_and_original_key(self):
        store = Store(Path(self.root.name) / "worker")
        workspace = {**store.workspace(), "audience": "Curious students", "tone": "Upbeat",
                     "language": "Spanish", "guardrails": "Avoid made-up dates"}
        store.save_workspace(workspace)
        with store.tx() as cx:
            save_settings(cx, {"enabled": True, "key": self.key})
        rid = store.create("Stars and the passage of time", "Aoede", "live", 550, pin_provider=True)
        store.save_workspace({**workspace, "tone": "Different tone"})
        with store.tx() as cx:
            save_settings(cx, {"enabled": True, "key": self.other})
        directory = store.root / rid
        directory.mkdir()
        (directory / "preflight.mp4").touch()
        script = {
            "continuity": {"subject": "Sunlight", "world": "Our solar system", "style": "Cinematic documentary"},
            "beats": [{"narration": voice, "action": shot, "end_state": "Visible sunlight"} for voice, shot in media.FIXTURE],
        }
        response = {"candidates": [{"content": {"parts": [{"text": json.dumps(script)}]}}]}
        with patch("cutline.engine.shutil.which", return_value="/fixture"), patch(
            "cutline.providers.json_body",
            side_effect=[response, DefiniteRejection("Offline test stopped at narration.")],
        ) as call:
            worker=Engine(store)
            self.assertTrue(worker.tick())  # Planning returns control to the supervisor.
            self.assertEqual(call.call_count, 1)
            self.assertTrue(worker.tick())  # Narration retains the same original pin.
        self.assertEqual(call.call_count, 2)
        endpoint, request, headers = call.call_args_list[0].args
        self.assertIn(DEFAULT_MODELS["text"], endpoint)
        self.assertEqual(headers, {"x-goog-api-key": self.key})
        prompt = json.loads(request["contents"][0]["parts"][0]["text"])
        self.assertEqual(prompt["creative_preferences"], {
            "audience": "Curious students", "tone": "Upbeat", "guardrails": "Avoid made-up dates"
        })
        self.assertIn("in English", request["systemInstruction"]["parts"][0]["text"])
        _, narration, headers = call.call_args_list[1].args
        self.assertEqual(narration["model"], DEFAULT_MODELS["narration"])
        self.assertEqual(headers, {"x-goog-api-key": self.key})

    def test_real_worker_polls_accepted_receipt_with_original_key_after_removal(self):
        self.assert_original_poll_after_settings_change(self.key, stored=True)

    def test_real_worker_polls_env_receipt_after_settings_cutover(self):
        self.assert_original_poll_after_settings_change(self.env["CUTLINE_GEMINI_KEY"], stored=False)

    def assert_original_poll_after_settings_change(self, original, *, stored):
        store = Store(Path(self.root.name) / "worker")
        if stored:
            with store.tx() as cx:
                save_settings(cx, {"enabled": True, "key": original})
        rid = store.create("Stars and the passage of time", "Aoede", "live", 550, pin_provider=True)
        directory = store.root / rid
        directory.mkdir()
        (directory / "preflight.mp4").touch()
        (directory / "script.json").write_text(json.dumps(media.FIXTURE))
        for ordinal in range(1, 5):
            (directory / f"voice-{ordinal}.wav").touch()
        with store.tx() as cx:
            manifest = [{"beat": 1, "model": DEFAULT_MODELS["video"], "seconds": 8, "ceiling": 64}]
            cx.execute("UPDATE runs SET state='running',manifest=? WHERE id=?", (json.dumps(manifest),rid))
        store.step(rid, "shot 1", 11, VIDEO_PROVIDER, 64)
        store.dispatch(rid, "shot 1")
        store.transition(rid, "shot 1", "accepted", receipt="fixture-id-123")
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state='queued' WHERE id=?", (rid,))
            change = {"enabled":False,"remove":True} if stored else {"enabled":True,"key":self.key}
            save_settings(cx, change)
        with patch("cutline.engine.shutil.which", return_value="/fixture"), patch(
            "cutline.providers.json_body", side_effect=ProviderError("Offline test stopped at poll.")
        ) as call:
            self.assertTrue(Engine(store).tick())
        call.assert_called_once()
        self.assertTrue(call.call_args.args[0].endswith("/fixture-id-123"))
        self.assertEqual(call.call_args.kwargs["headers"], {"x-goog-api-key": original})
        self.assertEqual(store.view(rid)["exposure"], 64)

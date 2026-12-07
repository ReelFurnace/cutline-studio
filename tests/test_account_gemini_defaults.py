from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, current_thread, main_thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.fernet import Fernet

from cutline.db import Conflict, Store
from cutline.provider_settings import (
    AccountKeySnapshot,
    DEFAULT_MODELS,
    ProviderSettingsError,
    account_key_snapshot,
    account_public_settings,
    load_for_run,
    pin_for_run,
    preserve_original_account_key,
    public_settings,
    resolve_for_request,
    save_account_key,
    save_settings,
)


class AccountGeminiTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base=Path(self.temp.name)
        self.account=Store(base/"accounts"/"alice",allow_legacy_key=False)
        self.workspace=Store(self.account.root/"owner-workspaces"/"studio",allow_legacy_key=False)
        self.other=Store(base/"accounts"/"bob",allow_legacy_key=False)
        self.environment={"CUTLINE_STORAGE_ENCRYPTION_KEY":Fernet.generate_key().decode(),
                          "CUTLINE_GEMINI_KEY":"server-env-never-for-private-accounts"}
        self.enterContext(patch.dict(os.environ,self.environment,clear=True))
        self.first="fake-first-account-key-3456"
        self.second="fake-second-account-key-7890"
        self.override="fake-workspace-override-2468"

    def test_preserve_original_server_key_once_and_respect_removal(self):
        with self.account.tx() as cx:
            self.assertTrue(preserve_original_account_key(cx))
            saved=account_public_settings(cx,include_key_mask=True)
            self.assertEqual(saved["masked_key"],"****unts")
            self.assertNotIn(self.environment["CUTLINE_GEMINI_KEY"],json.dumps(saved))
            save_account_key(cx,{"remove":True})
            self.assertFalse(preserve_original_account_key(cx))
        with self.other.tx() as cx:
            self.assertFalse(account_public_settings(cx)["configured"])
            save_settings(cx,{"enabled":False,"remove":True})
            self.assertFalse(preserve_original_account_key(cx))

    def set_default(self, key):
        with self.account.tx() as cx:
            return save_account_key(cx,{"key":key} if key else {"remove":True})

    def snapshot(self):
        with self.account.tx(False) as cx:
            return account_key_snapshot(cx)

    def create_run(self, *, target=None, request_id=None, account=None):
        target=target or self.workspace
        account=account or self.account
        return target.create("Why the sky is blue","Kore","live",550,request_id,
                             pin_provider=True,account=account,allow_legacy_key=False)

    @staticmethod
    def loaded(store, rid):
        with store.tx(False) as cx:
            run=dict(cx.execute("SELECT * FROM runs WHERE id=?",(rid,)).fetchone())
            return load_for_run(cx,run,allow_legacy=False)

    def test_snapshot_is_private_and_ui_only_returns_opted_in_mask(self):
        self.assertFalse(self.set_default(self.first).get("masked_key"))
        snapshot=self.snapshot()
        self.assertIsInstance(snapshot,AccountKeySnapshot)
        self.assertNotIn(self.first,snapshot.ciphertext)
        self.assertNotIn(snapshot.ciphertext,repr(snapshot))
        with self.account.tx(False) as cx:
            state=account_public_settings(cx,include_key_mask=True)
            self.assertEqual(state["masked_key"],"****3456")
            self.assertTrue(state["ready"])
            self.assertNotIn(self.first,json.dumps(state))
            self.assertNotIn("masked_key",account_public_settings(cx))
        with self.workspace.tx(False) as cx:
            implicit=public_settings(cx,inherited_key=snapshot,allow_legacy=False)
            self.assertNotIn("masked_key",implicit)
            self.assertEqual((implicit["source"],implicit["key_policy"]),("account","inherit"))
            state=public_settings(cx,inherited_key=snapshot,allow_legacy=False,include_key_mask=True)
            self.assertEqual(state["masked_key"],"****3456")
            self.assertNotIn(self.first,json.dumps(state))
            self.assertEqual(resolve_for_request(cx,inherited_key=snapshot,allow_legacy=False),
                             (self.first,DEFAULT_MODELS))
            self.assertEqual(cx.execute("SELECT count(*) FROM cutline_provider_versions").fetchone()[0],0)

    def test_account_rotation_and_removal_do_not_change_pins_across_restart(self):
        self.set_default(self.first)
        request_id=str(uuid4())
        first=self.create_run(request_id=request_id)
        self.assertEqual(self.loaded(self.workspace,first)[0],self.first)
        self.set_default(self.second)
        self.assertEqual(self.create_run(request_id=request_id),first)
        second=self.create_run()
        self.set_default(None)
        self.assertEqual(self.create_run(request_id=request_id),first)
        with self.assertRaisesRegex(ProviderSettingsError,"Save a Gemini API key"):
            self.create_run()
        reopened=Store(self.workspace.root,allow_legacy_key=False)
        self.assertEqual(self.loaded(reopened,first)[0],self.first)
        self.assertEqual(self.loaded(reopened,second)[0],self.second)
        for store in (reopened,self.account):
            for file in store.root.glob("studio.sqlite3*"):
                data=file.read_bytes()
                self.assertNotIn(self.first.encode(),data)
                self.assertNotIn(self.second.encode(),data)

    def test_admission_pins_snapshot_while_account_default_changes(self):
        for replacement in (self.second, None):
            with self.subTest(change="remove" if replacement is None else "rotate"):
                self.set_default(self.first)
                captured, proceed = Event(), Event()

                def pause_after_read(cx):
                    snapshot = account_key_snapshot(cx)
                    if current_thread() is not main_thread():
                        captured.set()
                        if not proceed.wait(5):
                            raise AssertionError("account default was not changed before admission continued")
                    return snapshot

                request_id = str(uuid4())
                with ThreadPoolExecutor(max_workers=1) as pool:
                    with patch("cutline.provider_settings.account_key_snapshot", side_effect=pause_after_read):
                        admission = pool.submit(self.create_run, request_id=request_id)
                        try:
                            self.assertTrue(captured.wait(5), "admission never read the account default")
                            self.set_default(replacement)
                        finally:
                            proceed.set()
                        admitted = admission.result(timeout=5)

                reopened = Store(self.workspace.root, allow_legacy_key=False)
                self.assertEqual(self.create_run(target=reopened, request_id=request_id), admitted)
                self.assertEqual(self.loaded(reopened, admitted), (self.first, DEFAULT_MODELS))
                if replacement:
                    newer = self.create_run(target=reopened)
                    self.assertEqual(self.loaded(reopened, newer), (replacement, DEFAULT_MODELS))
                else:
                    with self.assertRaisesRegex(ProviderSettingsError, "Save a Gemini API key"):
                        self.create_run(target=reopened)
                with self.assertRaisesRegex(ProviderSettingsError, "Save a Gemini API key"):
                    self.create_run(target=self.other, account=self.other)

    def test_workspace_override_disabling_and_explicit_inheritance_keep_old_pins(self):
        self.set_default(self.first)
        with self.workspace.tx() as cx:
            state=save_settings(cx,{"enabled":True,"key":self.override},inherited_key=self.snapshot())
            self.assertEqual((state["source"],state["key_policy"]),("workspace","override"))
        override_id=self.create_run()
        with self.workspace.tx() as cx:
            state=save_settings(cx,{"enabled":False,"remove":True},inherited_key=self.snapshot())
            self.assertEqual(state["key_policy"],"disabled")
        with self.assertRaisesRegex(ProviderSettingsError,"Enable Gemini"):
            self.create_run()
        with self.workspace.tx() as cx:
            state=save_settings(cx,{"enabled":True,"inherit":True},inherited_key=self.snapshot())
            self.assertEqual((state["source"],state["key_policy"]),("account","inherit"))
        inherited_id=self.create_run()
        self.assertEqual(self.loaded(self.workspace,override_id)[0],self.override)
        self.assertEqual(self.loaded(self.workspace,inherited_id)[0],self.first)

    def test_default_workspace_uses_own_db_and_other_account_cannot_inherit(self):
        self.set_default(self.first)
        rid=self.create_run(target=self.account)
        self.assertEqual(self.loaded(self.account,rid),(self.first,DEFAULT_MODELS))
        with self.assertRaisesRegex(Conflict,"active account"):
            self.create_run(account=self.other)
        with self.assertRaisesRegex(ProviderSettingsError,"Save a Gemini API key"):
            self.create_run(target=self.other,account=self.other)
        with self.other.tx(False) as cx:
            self.assertIsNone(account_key_snapshot(cx))
            self.assertFalse(public_settings(cx,allow_legacy=False)["ready"])

    def test_pin_collision_fails_closed_and_does_not_mutate_a_valid_old_version(self):
        self.set_default(self.first)
        first=self.create_run()
        snapshot=self.snapshot()
        conflicting=AccountKeySnapshot(snapshot.version,Fernet(
            self.environment["CUTLINE_STORAGE_ENCRYPTION_KEY"].encode()
        ).encrypt(self.second.encode()).decode())
        with self.assertRaisesRegex(ProviderSettingsError,"Unable to pin"):
            with self.workspace.tx() as cx:
                pin_for_run(cx,inherited_key=conflicting,allow_legacy=False)
        self.assertEqual(self.loaded(self.workspace,first)[0],self.first)

    def test_unreadable_account_key_never_falls_back_or_leaks_mask(self):
        self.set_default(self.first)
        with patch.dict(os.environ,{"CUTLINE_STORAGE_ENCRYPTION_KEY":Fernet.generate_key().decode()}):
            with self.account.tx(False) as cx:
                state=account_public_settings(cx,include_key_mask=True)
                self.assertTrue(state["configured"])
                self.assertFalse(state["ready"])
                self.assertIsNone(state["masked_key"])
            with self.assertRaisesRegex(ProviderSettingsError,"original storage key"):
                self.create_run()


if __name__=="__main__":
    unittest.main()

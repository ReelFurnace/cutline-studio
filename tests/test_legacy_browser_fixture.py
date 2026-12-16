"""The browser fixture serves real routes but cannot execute paid providers."""
import os
import socket
import subprocess
import unittest
from unittest.mock import patch

from cutline import providers
from tools.legacy_browser_fixture import FIXTURE_KEY,FixtureNetworkBlocked,running_fixture


class LegacyBrowserFixtureTests(unittest.TestCase):
    def test_settings_confirmed_remove_reports_no_effective_key_and_preserves_saved_run(self):
        with running_fixture() as fixture:
            before=fixture.snapshot("accepted")
            subprocess.run(["node","tests/settings-key-removal.cjs",fixture.url,fixture.studio.credential],
                           check=True,timeout=12)
            after=fixture.snapshot("accepted")
            self.assertFalse(after["current_key_configured"])
            for key in ("pin_identity_sha256","receipt_identity_sha256","exposure_cents","actions"):
                self.assertEqual(before[key],after[key],key)
            self.assertFalse(fixture.blocked)

    def test_hidden_tab_does_not_hold_settings_outcome_for_suspended_animation_frames(self):
        with running_fixture() as fixture:
            subprocess.run(["node","tests/settings-key-removal.cjs",fixture.url,fixture.studio.credential,"hide"],
                           check=True,timeout=12)
            self.assertFalse(fixture.blocked)

    def test_confirmed_settings_key_removal_reports_readback_failure_without_retry(self):
        with running_fixture() as fixture:
            subprocess.run(["node","tests/settings-key-removal.cjs",fixture.url,fixture.studio.credential,"readfail"],
                           check=True,timeout=12)
            self.assertFalse(fixture.snapshot("accepted")["current_key_configured"])
            self.assertFalse(fixture.blocked)

    def test_settings_key_removal_does_not_steal_focus_during_readback(self):
        with running_fixture() as fixture:
            subprocess.run(["node","tests/settings-key-removal.cjs",fixture.url,fixture.studio.credential,"background"],
                           check=True,timeout=12)
            self.assertFalse(fixture.blocked)

    def test_settings_falls_back_only_on_failed_focus_and_cleans_description_on_edit(self):
        for mode in ("refuse","redirect","input","reload","pagehide","scope-mismatch"):
            with self.subTest(mode=mode), running_fixture() as fixture:
                subprocess.run(["node","tests/settings-key-removal.cjs",fixture.url,fixture.studio.credential,mode],
                               check=True,timeout=12)
                self.assertFalse(fixture.snapshot("accepted")["current_key_configured"])
                self.assertFalse(fixture.blocked)

    def test_live_disabled_fixture_captures_actual_redacted_pin_recovery(self):
        with patch.dict(os.environ,{"CUTLINE_ENABLE_LIVE":"outside-fixture"}):
            with running_fixture() as fixture:
                root=fixture.store.root
                report=fixture.check()
                self.assertEqual(report["status"],"http_fixture_verified")
                self.assertEqual(report["browser_status"],"not_run")
                self.assertEqual(report["screen_reader_status"],"not_run")
                self.assertFalse(report["paid_dialog_fixture"])
                self.assertEqual(report["replacement"]["actions"]["replace"]["reason_code"],"LIVE_PAUSED")
                before,after=(report["current_key_removal"][key] for key in ("before","after"))
                self.assertTrue(before["current_key_configured"])
                self.assertFalse(after["current_key_configured"])
                self.assertEqual(before["pin_identity_sha256"],after["pin_identity_sha256"])
                self.assertEqual(before["receipt_identity_sha256"],after["receipt_identity_sha256"])
                self.assertEqual(before["exposure_cents"],after["exposure_cents"])
                self.assertFalse(fixture.studio.worker)
            self.assertFalse(root.exists(),"fixture data is always disposable")
            self.assertEqual(os.environ["CUTLINE_ENABLE_LIVE"],"outside-fixture")

    def test_isolated_replacement_uses_real_consent_and_stale_quote_routes(self):
        with running_fixture(paid_dialog=True) as fixture:
            report=fixture.check()
            quote=report["replacement"]["actions"]["replace"]["quote"]
            path="/api/runs/"+fixture.runs["replacement"]+"/replace"
            before=fixture.snapshot("replacement")
            self.assertEqual(fixture.request(path,{**quote,"confirmed":False})[0],409)
            self.assertEqual(fixture.request("/__fixture/stale-replacement",{})[0],403)
            self.assertEqual(fixture.snapshot("replacement"),before)
            self.assertEqual(fixture.request("/__fixture/stale-replacement",{},control=True)[0],200)
            self.assertEqual(fixture.request(path,{**quote,"confirmed":True})[0],409)
            stale=fixture.snapshot("replacement")
            self.assertEqual(stale["state"],"hold")
            self.assertEqual(stale["exposure_cents"],before["exposure_cents"])
            fresh=stale["actions"]["replace"]["quote"]
            self.assertNotEqual(fresh["quote_id"],quote["quote_id"])
            self.assertEqual(fixture.request(path,{**fresh,"confirmed":True})[0],200)
            after=fixture.snapshot("replacement")
            self.assertEqual(after["state"],"queued")
            self.assertEqual(after["exposure_cents"],before["exposure_cents"])
            self.assertEqual(after["pin_identity_sha256"],before["pin_identity_sha256"])
            self.assertEqual(fixture.request(path,{**fresh,"confirmed":True})[0],409)
            self.assertEqual(fixture.blocked,[],"no provider or external transport should even be attempted")

    def test_fixture_blocks_provider_transport_and_external_socket_before_io(self):
        with running_fixture(paid_dialog=True) as fixture:
            with self.assertRaises(FixtureNetworkBlocked):
                providers.Live(key=FIXTURE_KEY).submit({})
            with socket.socket() as channel:
                with self.assertRaises(FixtureNetworkBlocked):
                    channel.connect(("203.0.113.1",443))
            self.assertEqual(fixture.blocked,["provider_transport","external_socket"])
            self.assertIsNone(fixture.studio.worker)


if __name__=="__main__":
    unittest.main()

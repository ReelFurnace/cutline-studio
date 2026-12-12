"""#76: uninstalled host candidate. Real switch logic, inert Compose boundary."""
import copy
import json
from pathlib import Path
import shutil
import tempfile
import types
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.execution import TrustedScope
from cutline.v3.store import V3Store
from tools.v3_restore_inventory import (RecoveryError, create_fixture_controls, digest, inventory,
                                        read_json, save_new, seal_contract)
from tools.v3_restore_launch_gate import FixtureGate, FLOOR, REGISTRY, fixture_resources
from tools.v3_restore_rehearsal import PASSWORD, ROOT, offline_environment

INCOMING = REGISTRY + "sha256:" + "a" * 64
FALLBACK = REGISTRY + "sha256:" + "b" * 64


class InertController:
    """No system calls, no real process, no service-name operations."""
    cid = "7" * 64

    def __init__(self):
        self.calls, self.record = [], None

    def prepare(self, ticket):
        self.record = {**ticket, "cid": self.cid, "state": "created"}
        return self.cid

    def inspect(self, cid):
        if cid != self.cid:
            raise AssertionError("wrong candidate")
        return copy.deepcopy(self.record)

    def start(self, cid):
        self.calls.append(("start", cid))
        self.record["state"] = "running"

    def stop(self, cid):
        self.calls.append(("stop", cid))
        self.record["state"] = "stopped"

    def remove(self, cid):
        self.calls.append(("remove", cid))
        self.record = None


class OfflineLaunchGate(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sockets = self.enterContext(offline_environment())
        self.root, self.controls = self.temp / "data", self.temp / "controls"
        self.store = Store(self.root, allow_legacy_key=False)
        self.studio = Studio(self.store, PASSWORD)
        V3Store(self.store, TrustedScope("owner", "default"))
        self.studio.tenants.admission.bootstrap()
        self.contract = seal_contract(self.root)
        create_fixture_controls(self.controls)
        (self.controls / "admission.lock").touch(mode=0o600)
        self.helper = types.ModuleType("disposable_host")
        path = ROOT / "deploy/node404/deploy-cutline"
        exec(compile(path.read_bytes(), str(path), "exec"), self.helper.__dict__)
        self.helper.CONFIG = self.controls
        self.runtime = dict(self.helper.PAID_OFF, CUTLINE_PUBLIC_SIGNUP="0")
        self.images = {image: dict(commit=symbol * 40, image_id="sha256:" + symbol * 64,
                                  reader=2, labels={**self.contract["required_image_labels"], self.helper.GATE_LABEL: "1"})
                       for image, symbol in ((INCOMING, "c"), (FALLBACK, "d"))}
        self.authority = {"schema": FLOOR, "generation": 5, "minimum_reader": 2,
                          "resources": fixture_resources(self.root, self.controls),
                          "inventory_sha256": digest(inventory(self.root, self.contract)),
                          "images": copy.deepcopy(self.images)}
        self.spawns, self.retirements = [], []

    def gate(self):
        save_new(self.controls / "reader-floor.json", self.authority)
        return FixtureGate(self.root, self.controls, self.contract, digest(self.authority))

    def replay_switch(self, verify, *, historical_diagnostic=True):
        host = self.helper
        write = host.write_override
        gate = self.gate()
        with gate.exclusive(host, self.images.get, historical_diagnostic=historical_diagnostic) as check:
            def persist(path, image, runtime):
                check("persist", image, runtime)
                write(path, image, runtime)

            def compose(override, action, *args):
                if action in ("stop", "down"):
                    self.retirements.append(action)
                if action == "up":
                    service = read_json(override)["services"]["studio"]
                    image = service["image"]
                    check("rollback" if override.name == "rollback.json" else "launch", image, service["environment"])
                    self.spawns.append(image)
                return ("inert",)

            # Intercept all calls to host processes, network probes and
            # mount assertions. The root-owned host marker is simulated as
            # held; the fixture gate separately checks its actual bytes.
            # No launch is executed even on success.
            with patch.multiple(host, write_override=persist, compose=compose, verify=verify,
                                assert_gate_mounted=lambda: None, assert_paid_off=lambda: None,
                                paid_activation_required=lambda: True,
                                invoke=lambda command: self.assertEqual(command, "inert")):
                host.switch(INCOMING, FALLBACK, self.runtime, prior_budget_compatible=True,
                            budget_activated=True, prior_contract_compatible=True, contract_activated=True,
                            prior_asset_compatible=True, asset_activated=True)

    def tearDown(self):
        self.assertEqual(self.sockets.call_count, 0)

    def test_proposed_entry_refuses_real_switch_before_unowned_launch(self):
        prior = self.controls / "current.image.json"
        self.helper.write_override(prior, FALLBACK, self.runtime)
        original = prior.read_bytes()
        with patch.object(self.helper, "write_production_file", side_effect=AssertionError("no override write")):
            with self.assertRaisesRegex(RecoveryError, "^EXACT_ATTEMPT_OWNERSHIP_UNAVAILABLE$"):
                self.replay_switch(lambda _: self.fail("no readiness"), historical_diagnostic=False)
        self.assertEqual((self.spawns, self.retirements), ([], []))
        self.assertEqual(prior.read_bytes(), original)

    def test_default_gate_refuses_direct_fallback_and_unbound_controller(self):
        gate = self.gate()
        with gate.exclusive(self.helper, self.images.get) as check:
            for action in ("launch", "rollback", "persist"):
                with self.assertRaisesRegex(RecoveryError, "^EXACT_ATTEMPT_OWNERSHIP_UNAVAILABLE$"):
                    check(action, FALLBACK, self.runtime)
            with self.assertRaisesRegex(RecoveryError, "^EXACT_ATTEMPT_OWNERSHIP_UNAVAILABLE$"):
                with gate.owned_candidate(check, INCOMING, self.runtime):
                    self.fail("no ownership contract")
        self.assertFalse(self.controls.joinpath("attempt").exists())

    def test_wrong_gate_or_stale_lease_cannot_start_another_volume(self):
        gate, fake = self.gate(), InertController()
        other = self.temp / "other"
        shutil.copytree(self.root, other)
        save_new(other / "RESTORE_HOLD.json", {"dispatch_held": True})
        second = FixtureGate(other, self.controls, self.contract, gate.expected_floor)
        with gate.exclusive(self.helper, self.images.get) as check:
            with self.assertRaisesRegex(RecoveryError, "NO_READER_LEASE"):
                with second.owned_candidate(check, INCOMING, self.runtime, controller=fake):
                    self.fail("foreign gate lease")
            with self.assertRaisesRegex(RecoveryError, "NO_READER_LEASE"):
                with gate.owned_candidate(lambda *args: True, INCOMING, self.runtime, controller=fake):
                    self.fail("a callback is not a lease")
        with self.assertRaisesRegex(RecoveryError, "NO_READER_LEASE"):
            with gate.owned_candidate(check, INCOMING, self.runtime, controller=fake):
                self.fail("expired lease")
        self.assertEqual(fake.calls, [])

    def assert_substitution_held(self, path, *, after_start=False):
        gate, fake = self.gate(), InertController()
        original = self.temp / "moved"
        def replace():
            path.rename(original)
            if original.is_dir():
                shutil.copytree(original, path)
            else:
                shutil.copy2(original, path)
        prepare = fake.prepare
        def changed(ticket):
            cid = prepare(ticket)
            if not after_start:
                replace()
            return cid
        fake.prepare = changed
        with gate.exclusive(self.helper, self.images.get) as check:
            with self.assertRaisesRegex(RecoveryError, "READER_RESOURCES_CHANGED"):
                with gate.owned_candidate(check, INCOMING, self.runtime, controller=fake):
                    self.assertTrue(after_start)
                    replace()
        if after_start:
            self.assertEqual(fake.calls, [(op, fake.cid) for op in ("start", "stop", "remove")])
        else:
            self.assertNotIn(("start", fake.cid), fake.calls)
        self.assertFalse((self.controls / "attempt/retired.json").exists())
        # A fresh object cannot authorize the replacement with old controls.
        other = FixtureGate(self.root, self.controls, self.contract, gate.expected_floor)
        with other.exclusive(self.helper, self.images.get) as second:
            with self.assertRaisesRegex(RecoveryError, "READER_RESOURCES_CHANGED"):
                second("inspect", INCOMING, self.runtime)

    def test_identical_copy_at_same_path_cannot_start(self):
        self.assert_substitution_held(self.root)

    def test_control_directory_replaced_before_start(self):
        self.assert_substitution_held(self.controls)

    def test_lock_file_replaced_before_start(self):
        self.assert_substitution_held(self.controls / "admission.lock")

    def test_volume_replaced_during_readiness_retires_exact_attempt_and_holds(self):
        self.assert_substitution_held(self.root, after_start=True)

    def test_lock_replaced_during_readiness_retires_exact_attempt_and_holds(self):
        self.assert_substitution_held(self.controls / "admission.lock", after_start=True)

    def test_owned_simulation_retires_exact_candidate_on_floor_change(self):
        gate, fake = self.gate(), InertController()
        with gate.exclusive(self.helper, self.images.get) as check:
            with self.assertRaisesRegex(RecoveryError, "READER_FLOOR_HOLD"):
                with gate.owned_candidate(check, INCOMING, self.runtime, controller=fake):
                    self.authority["generation"] += 1
                    (self.controls / "reader-floor.json").write_text(json.dumps(self.authority))
        self.assertEqual(fake.calls, [(op, fake.cid) for op in ("start", "stop", "remove")])
        self.assertTrue((self.controls / "attempt/retired.json").is_file())

    def test_owned_simulation_retires_after_failed_readiness_without_using_fallback(self):
        gate, fake = self.gate(), InertController()
        prior = self.controls / "current.image.json"
        self.helper.write_override(prior, FALLBACK, self.runtime)
        original = prior.read_bytes()
        with gate.exclusive(self.helper, self.images.get) as check:
            with self.assertRaisesRegex(RuntimeError, "not ready"):
                with gate.owned_candidate(check, INCOMING, self.runtime, controller=fake):
                    self.images[FALLBACK]["image_id"] = "sha256:" + "0"*64
                    raise RuntimeError("not ready")
        self.assertEqual(fake.calls, [(op, fake.cid) for op in ("start", "stop", "remove")])
        self.assertEqual(prior.read_bytes(), original)

    def test_identity_change_never_retires_an_unrelated_instance_or_reuses_ticket(self):
        gate, fake = self.gate(), InertController()
        with gate.exclusive(self.helper, self.images.get) as check:
            with self.assertRaisesRegex(RecoveryError, "ATTEMPT_IDENTITY_HOLD"):
                with gate.owned_candidate(check, INCOMING, self.runtime, controller=fake):
                    fake.record["nonce"] = "unrelated"
            with self.assertRaises(FileExistsError):
                with gate.owned_candidate(check, INCOMING, self.runtime, controller=fake):
                    self.fail("stale attempt reused")
        self.assertEqual(fake.calls, [("start", fake.cid)])
        self.assertFalse((self.controls / "attempt/retired.json").exists())

    def test_failed_stop_readback_never_claims_removal(self):
        gate, fake = self.gate(), InertController()
        with gate.exclusive(self.helper, self.images.get) as check:
            with patch.object(fake, "stop", return_value=None):
                with self.assertRaisesRegex(RecoveryError, "ATTEMPT_STOP_HOLD"):
                    with gate.owned_candidate(check, INCOMING, self.runtime, controller=fake):
                        pass
        self.assertEqual(fake.calls, [("start", fake.cid)])
        self.assertFalse((self.controls / "attempt/retired.json").exists())

    def test_failed_removal_readback_keeps_hold(self):
        gate, fake = self.gate(), InertController()
        with gate.exclusive(self.helper, self.images.get) as check:
            with patch.object(fake, "remove", return_value=None):
                with self.assertRaisesRegex(RecoveryError, "ATTEMPT_REMOVAL_HOLD"):
                    with gate.owned_candidate(check, INCOMING, self.runtime, controller=fake):
                        pass
        self.assertFalse((self.controls / "attempt/retired.json").exists())

    def test_admitted_launch_uses_exact_digest_and_persists_it(self):
        with patch.object(self.helper, "image_label", lambda image, k: self.images[image]["labels"].get(k)):
            self.helper.assert_gate_image(INCOMING)
            self.helper.assert_gate_image(FALLBACK)
        self.replay_switch(lambda runtime: self.assertEqual(runtime, self.runtime))
        self.assertEqual(self.spawns, [INCOMING])
        self.assertEqual(read_json(self.controls / "current.image.json")["services"]["studio"]["image"], INCOMING)

    def test_compatible_fallback_rechecked_after_failed_readiness(self):
        def verify(runtime):
            if self.spawns == [INCOMING]:
                raise RuntimeError("fixture not ready")
        with self.assertRaisesRegex(RuntimeError, "fixture not ready"):
            self.replay_switch(verify)
        self.assertEqual(self.spawns, [INCOMING, FALLBACK])

    def test_missing_admission_label_is_never_approved(self):
        del self.authority["images"][INCOMING]["labels"][self.helper.GATE_LABEL]
        self.images = copy.deepcopy(self.authority["images"])
        with self.assertRaisesRegex(RecoveryError, "READER_NOT_APPROVED"):
            self.replay_switch(lambda _: self.fail("no readiness"))
        self.assertEqual(self.spawns, [])

    def test_wrong_admission_label_on_fallback_is_never_approved(self):
        self.authority["images"][FALLBACK]["labels"][self.helper.GATE_LABEL] = "0"
        self.images = copy.deepcopy(self.authority["images"])
        with self.assertRaisesRegex(RecoveryError, "READER_NOT_APPROVED"):
            self.replay_switch(lambda _: self.fail("no readiness"))
        self.assertEqual(self.spawns, [])

    def test_numeric_commit_is_not_a_revision(self):
        self.authority["images"][INCOMING]["commit"] = int("1"*40)
        self.images = copy.deepcopy(self.authority["images"])
        with self.assertRaisesRegex(RecoveryError, "READER_NOT_APPROVED"):
            self.replay_switch(lambda _: self.fail("no readiness"))
        self.assertEqual(self.spawns, [])

    def test_advanced_inventory_after_failed_readiness_blocks_fallback(self):
        def verify(runtime):
            (self.root / "additional-history").write_text("non-rollbackable change")
            raise RuntimeError("fixture not ready")
        with self.assertRaisesRegex(RecoveryError, "SAVED_HISTORY_CHANGED"):
            self.replay_switch(verify)
        self.assertEqual(self.spawns, [INCOMING])
        self.assertFalse((self.controls / "current.image.json").exists())

    def test_old_reader_refused_even_as_proposed_fallback(self):
        self.authority["images"][FALLBACK]["reader"] = 1
        with self.assertRaisesRegex(RecoveryError, "READER_NOT_APPROVED"):
            self.replay_switch(lambda _: self.fail("no readiness"))
        self.assertEqual(self.spawns, [])
        self.assertFalse((self.controls / "current.image.json").exists())

    def test_unapproved_incoming_identity_never_spawns(self):
        self.images[INCOMING]["commit"] = "0" * 40
        with self.assertRaisesRegex(RecoveryError, "READER_IDENTITY_CHANGED"):
            self.replay_switch(lambda _: self.fail("no readiness"))
        self.assertEqual(self.spawns, [])

    def test_fallback_identity_changes_after_incoming_health_check(self):
        def verify(runtime):
            self.images[FALLBACK]["image_id"] = "sha256:" + "0" * 64
            raise RuntimeError("fixture failed health")
        with self.assertRaisesRegex(RecoveryError, "READER_IDENTITY_CHANGED"):
            self.replay_switch(verify)
        self.assertEqual(self.spawns, [INCOMING])
        self.assertFalse((self.controls / "current.image.json").exists())

    def test_negative_witness_failed_readiness_has_no_retirement_on_stale_fallback(self):
        # The original helper is NOT lifecycle-safe with this check bolted on.
        # Record the gap, not an assertion of successful rollback.
        prior = self.controls / "current.image.json"
        self.helper.write_override(prior, FALLBACK, self.runtime)
        original = prior.read_bytes()
        def verify(runtime):
            self.images[FALLBACK]["image_id"] = "sha256:" + "0"*64
            raise RuntimeError("fixture not ready")
        with self.assertRaisesRegex(RecoveryError, "READER_IDENTITY_CHANGED"):
            self.replay_switch(verify)
        self.assertEqual(self.spawns, [INCOMING])
        self.assertEqual(self.retirements, [])
        self.assertEqual(prior.read_bytes(), original)
        self.assertTrue(self.controls.joinpath("paid-activation-required-v1").is_file())

    def test_negative_witness_changed_floor_after_readiness_has_no_retirement(self):
        prior = self.controls / "current.image.json"
        self.helper.write_override(prior, FALLBACK, self.runtime)
        original = prior.read_bytes()
        def verify(runtime):
            self.authority["generation"] += 1
            (self.controls / "reader-floor.json").write_text(json.dumps(self.authority))
        with self.assertRaisesRegex(RecoveryError, "READER_FLOOR_HOLD"):
            self.replay_switch(verify)
        self.assertEqual(self.spawns, [INCOMING])
        self.assertEqual(self.retirements, [])
        self.assertEqual(prior.read_bytes(), original)

    def test_same_image_requires_fresh_floor_unchanged_history_and_exclusive_lease(self):
        gate = self.gate()
        with gate.exclusive(self.helper, self.images.get) as check:
            check("same_image", INCOMING, self.runtime)
            with self.assertRaisesRegex(RecoveryError, "PAID_ACTIVATION_FORBIDDEN"):
                check("same_image", INCOMING, dict(self.runtime, CUTLINE_ENABLE_LIVE="1"))
            with self.assertRaisesRegex(RecoveryError, "IMMUTABLE_IMAGE_REQUIRED"):
                check("same_image", "cutline-studio-studio:release-abcdef0", self.runtime)
            with self.assertRaisesRegex(RuntimeError, "active; retry after it settles"):
                with gate.exclusive(self.helper, self.images.get):
                    self.fail("overlapping host readers")
            (self.root / "extra").write_text("changed snapshot")
            with self.assertRaisesRegex(RecoveryError, "SAVED_HISTORY_CHANGED"):
                check("same_image", INCOMING, self.runtime)
            self.authority["generation"] -= 1
            (self.controls / "reader-floor.json").write_text(json.dumps(self.authority))
            with self.assertRaisesRegex(RecoveryError, "READER_FLOOR_HOLD"):
                check("same_image", INCOMING, self.runtime)
        with self.assertRaisesRegex(RecoveryError, "NO_READER_LEASE"):
            check("same_image", INCOMING, self.runtime)

    def test_restored_data_does_not_start_on_image_identity_alone(self):
        save_new(self.temp / "RESTORE_HOLD.json", {"dispatch_held": True})
        with self.assertRaisesRegex(RecoveryError, "RESTORE_HELD"):
            self.replay_switch(lambda _: self.fail("no readiness"))
        self.assertEqual(self.spawns, [])

"""Offline #76 proposal. No Docker client, installer, deploy or service entry.

An externally pinned *fixture* reader floor is a separate decision from saved
data compatibility. Hosts must never import this module from a checkout. It
models how to check an image before persisting its override and again before
spawn, under a host-held admission lease. No check here grants paid activity.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import secrets
import stat

from tools.v3_restore_inventory import (digest, inventory, read_json, require,
                                        save_new, validate_fixture_controls)

REGISTRY = "ghcr.io/reelfurnace/cutline-studio@"
FLOOR = "cutline.disposable-reader-floor.v1"
IMAGE_ID = re.compile("sha256:[0-9a-f]{64}")


def _identity(path, *, directory=False):
    item = path.lstat()
    require(path.resolve() == path and (stat.S_ISDIR(item.st_mode) if directory else stat.S_ISREG(item.st_mode)),
            "READER_RESOURCES_CHANGED")
    return [item.st_dev, item.st_ino]


def fixture_resources(data, controls):
    """Enroll once, outside the lease, in the externally pinned fixture floor."""
    return {"volume": _identity(data, directory=True), "controls": _identity(controls, directory=True),
            "lock": _identity(controls / "admission.lock")}


@dataclass(frozen=True, eq=False)
class _Lease:
    owner: object
    resources_sha: str
    volume: tuple
    authorize: object

    def validate(self):
        require(self in self.owner._issued, "NO_READER_LEASE")
        require(digest(fixture_resources(self.owner.data, self.owner.controls)) == self.resources_sha,
                "READER_RESOURCES_CHANGED")

    def __call__(self, action, image, runtime):
        self.validate()
        return self.authorize(action, image, runtime)


@dataclass(frozen=True)
class FixtureGate:
    data: Path
    controls: Path
    contract: dict
    # Pinned outside BOTH the volume and the mutable control file. Reusing
    # the digest of a rolled-back floor from the same snapshot is not safe.
    expected_floor: str
    _issued: set = field(default_factory=set, init=False, repr=False, compare=False)

    @contextmanager
    def exclusive(self, helper, inspect, *, historical_diagnostic=False):
        require(self.data.resolve() == self.data and self.controls.resolve() == self.controls
                and not self.controls.is_relative_to(self.data) and not self.data.is_relative_to(self.controls),
                "READER_CONTROLS_NOT_EXTERNAL")
        resources = fixture_resources(self.data, self.controls)

        def check(action, image, runtime):
            require(action in ("persist", "launch", "rollback", "same_image", "inspect"), "NO_READER_LEASE")
            require(all(runtime.get(k) == "0" for k in helper.PAID_OFF), "PAID_ACTIVATION_FORBIDDEN")
            require(isinstance(image, str) and image.startswith(REGISTRY)
                    and IMAGE_ID.fullmatch(image[len(REGISTRY):]), "IMMUTABLE_IMAGE_REQUIRED")
            policy = read_json(self.controls / "reader-floor.json")
            require(type(policy) is dict and digest(policy) == self.expected_floor and policy.get("schema") == FLOOR
                    and type(policy.get("generation")) is int and policy["generation"] > 0
                    and type(policy.get("minimum_reader")) is int and policy["minimum_reader"] > 0
                    and type(policy.get("images")) is dict, "READER_FLOOR_HOLD")
            require(policy.get("resources") == resources, "READER_RESOURCES_CHANGED")
            expected = policy["images"].get(image)
            require(type(expected) is dict and type(expected.get("reader")) is int
                    and expected["reader"] >= policy["minimum_reader"]
                    and type(expected.get("image_id")) is str and IMAGE_ID.fullmatch(expected["image_id"])
                    and type(expected.get("commit")) is str and re.fullmatch("[a-f0-9]{40}", expected["commit"])
                    and type(expected.get("labels")) is dict
                    and expected["labels"].get(helper.GATE_LABEL) == "1", "READER_NOT_APPROVED")
            observed = inspect(image)
            require(type(observed) is dict and digest(observed) == digest(expected), "READER_IDENTITY_CHANGED")
            validate_fixture_controls(self.controls, self.contract, observed["labels"])
            require(not os.path.lexists(self.data.parent / "RESTORE_HOLD.json")
                    and not os.path.lexists(self.data / "RESTORE_HOLD.json"), "RESTORE_HELD")
            helper.assert_idle(self.data, require_contract=True)
            require(digest(inventory(self.data, self.contract)) == policy.get("inventory_sha256"),
                    "SAVED_HISTORY_CHANGED")
            # Existing Compose cannot prove ownership of the specific
            # attempted instance. Only replay that historic behavior in
            # inert failure witnesses, never as the default decision.
            require(action in ("inspect", "same_image") or historical_diagnostic is True,
                    "EXACT_ATTEMPT_OWNERSHIP_UNAVAILABLE")
            lease.validate()
            return expected["image_id"]

        with helper.exclusive_admission(self.controls / "admission.lock"):
            require(not self._issued, "NO_READER_LEASE")
            lease = _Lease(self, digest(resources), tuple(resources["volume"]), check)
            self._issued.add(lease)
            try:
                lease.validate()
                yield lease
            finally:
                self._issued.remove(lease)

    @contextmanager
    def owned_candidate(self, lease, image, runtime, *, controller=None):
        """Proposed pre-spawn boundary, only for a stopped disposable candidate.

        The existing Compose switch supplies no identity-bound controller:
        reject it BEFORE its first override or launch. Only the unit-test
        double models prepare/inspect/start/retire, never an old service name.
        A missing or contradictory readback leaves the attempt held.
        """
        require(type(lease) is _Lease and lease.owner is self and lease in self._issued, "NO_READER_LEASE")
        image_id = lease("inspect", image, runtime)
        required = ("prepare", "inspect", "start", "stop", "remove")
        require(all(callable(getattr(controller, name, None)) for name in required),
                "EXACT_ATTEMPT_OWNERSHIP_UNAVAILABLE")
        identity = {"nonce": secrets.token_hex(16), "image": image, "image_id": image_id,
                    "floor": self.expected_floor, "volume": list(lease.volume),
                    "restart": "no"}
        # Never overwrite an unfinished attempt, even if it was interrupted
        # before the stopped candidate's CID could be retained.
        journal = self.controls / "attempt"
        journal.mkdir(mode=0o700, exist_ok=False)
        directory_id = _identity(journal, directory=True)
        def check_journal():
            lease.validate()
            require(_identity(journal, directory=True) == directory_id, "READER_RESOURCES_CHANGED")
        check_journal()
        save_new(journal / "intent.json", identity)
        check_journal()
        cid = controller.prepare(read_json(journal / "intent.json"))
        require(type(cid) is str and re.fullmatch("[0-9a-f]{64}", cid), "ATTEMPT_IDENTITY_HOLD")
        ticket = {**identity, "cid": cid}
        def observed():
            record = controller.inspect(cid)
            require(type(record) is dict
                    and record.get("state") in ("created", "running", "stopped")
                    and digest(record) == digest({**ticket, "state": record["state"]}), "ATTEMPT_IDENTITY_HOLD")
            return record["state"]

        require(observed() == "created", "ATTEMPT_IDENTITY_HOLD")
        try:
            check_journal()
            save_new(journal / "candidate.json", ticket)
            require(observed() == "created", "ATTEMPT_IDENTITY_HOLD")
            lease("inspect", image, runtime)
            check_journal()
            require(read_json(journal / "candidate.json") == ticket, "ATTEMPT_IDENTITY_HOLD")
            lease.validate()
            controller.start(cid)
            require(observed() == "running", "ATTEMPT_START_HOLD")
            lease.validate()
            yield cid
            lease("inspect", image, runtime)
        finally:
            # Cleanup uses the retained attempt, NOT the now possibly stale
            # approval of this or a fallback image. No name-based stop/down.
            if observed() == "running":
                controller.stop(cid)
            require(observed() in ("created", "stopped"), "ATTEMPT_STOP_HOLD")
            controller.remove(cid)
            require(controller.inspect(cid) is None, "ATTEMPT_REMOVAL_HOLD")
            check_journal()
            require(read_json(journal / "candidate.json") == ticket, "ATTEMPT_IDENTITY_HOLD")
            save_new(journal / "retired.json", {"ticket": digest(ticket)})

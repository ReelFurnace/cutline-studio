"""Single-volume local graph execution with durable claims and verified reuse.

No live provider adapter is constructed here. Explicit synthetic transport
hooks exercise acknowledgement loss/recovery without claiming paid readiness.
"""
from dataclasses import dataclass
from contextlib import nullcontext
import fcntl
import json
import os
from pathlib import Path
import tempfile
from ..admission import AuthorityUnavailable
from types import MappingProxyType
from typing import Mapping

from ..db import Conflict
from .assets import AssetRevision, AssetStore
from .caption_hold import PinnedSpeechWindowMismatch
from .execution import ExecutionRevision, NodeSpec, canonical, digest_json
from .private_gain_execution_revision import GAIN_EXEC_COMPILER
from .store import Claim, V3Store


class OperationAccepted(Exception):
    """A synthetic handler accepted a job; persist its original receipt."""
    def __init__(self, receipt):
        self.receipt = receipt
        super().__init__("An offline operation was accepted.")


class OperationPending(Exception):
    """Polling made no terminal progress. Yield rather than busy-looping."""


@dataclass(frozen=True)
class NodeContext:
    run_id: str
    revision: ExecutionRevision
    node: NodeSpec
    inputs: Mapping[str, AssetRevision]
    assets: AssetStore
    store: V3Store
    claim: Claim

    def cancelled(self):
        run = self.store.get_run(self.run_id)
        return run is None or run["cancel_requested"]

    def fixture_dispatch(self):
        """Record before a synthetic transport call, never a paid authorization."""
        self.store.record_fixture_dispatch(self.claim)


class Worker:
    def __init__(self, store: V3Store, *, handlers: Mapping, poll_handlers: Mapping | None = None):
        self.store = store
        self.dispatch_guard = None
        self.handlers = dict(handlers)
        self.poll_handlers = dict(poll_handlers or {})
        if any(not callable(h) for h in (*self.handlers.values(), *self.poll_handlers.values())):
            raise ValueError("Node handlers must be callable.")
        if type(store) is V3Store and store._private_compiler == GAIN_EXEC_COMPILER:
            from .private_gain_vault import existing_private_gain_assets, existing_private_gain_directory

            self.assets = existing_private_gain_assets(store)
            self.work_directory = existing_private_gain_directory(store.root, "work")
        else:
            self.assets = AssetStore(store)
            self.work_directory = self.assets.private_directory("work")

    def _inputs(self, revision, node, run_id):
        nodes = {n.node_id: n for n in revision.nodes}
        ancestors = set()
        def visit(node_id):
            if node_id in ancestors:
                return
            ancestors.add(node_id)
            for dep in nodes[node_id].dependencies:
                visit(dep)
        for dep in node.dependencies:
            visit(dep)
        saved = self.store.completed_assets(run_id)
        inputs = {}
        for node_id in ancestors:
            source = nodes[node_id]
            revision_id = saved.get(source.asset_id)
            if not revision_id:
                raise Conflict("A required predecessor has no saved output.")
            asset = self.assets.get(revision_id)
            if asset.kind != source.artifact_kind:
                raise Conflict("A predecessor output has an incompatible type.")
            self.assets.path(asset, verify=True)
            inputs[source.asset_id] = asset
        return MappingProxyType(inputs)

    @staticmethod
    def _silence(context, destination):
        audio = context.node.request["audio"]
        destination.write_text(canonical({"schema_version": "cutline.silence.v1", "audio_id": audio["id"],
                                          "duration_frames": audio["planned_duration_frames"], "intentional": True}), encoding="utf-8")
        return {"schema_version": "cutline.silence.v1"}

    def _recover(self):
        self.store.recover_interrupted()

    def _handler_asset(self, context, result):
        return None  # Ordinary handlers must emit a measured file, not an asset.

    def _complete(self, context, asset_revision_id):
        self.store.complete(context.claim, asset_revision_id)

    def tick(self, run_id: str | None = None) -> bool:
        """Perform at most one node. Another worker cannot reclaim active work."""
        lock_path = self.store.root / "v3-worker.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            self._recover()
            claim = self.store.claim_next(run_id, accepted_kinds=self.poll_handlers.keys())
            if claim is None:
                return False
            try:
                if self.dispatch_guard:
                    self.dispatch_guard(claim.run_id)
                revision = self.store.load_revision(claim.run_id)
                node = next(n for n in revision.nodes if n.node_id == claim.node_id)
                if revision.revision_id != claim.revision_id or digest_json(node.to_dict()) != claim.node_digest:
                    raise Conflict("The node request no longer matches its admitted revision.")
                inputs = self._inputs(revision, node, claim.run_id)
                context = NodeContext(claim.run_id, revision, node, inputs, self.assets, self.store, claim)
                source = node.request.get("source_revision_id") or self.store.reusable_asset(claim)
                if source:
                    asset = self.assets.get(source)
                    if asset.kind != node.artifact_kind:
                        raise Conflict("The reusable asset does not match this node's output type.")
                    self.assets.path(asset, verify=True)
                    self._complete(context, asset.revision_id)
                    return True
                if claim.state == "accepted":
                    handler = self.poll_handlers[node.kind]
                else:
                    if context.cancelled():
                        self.store.fail(claim, code="CANCELLED")
                        return True
                    handler = self._silence if node.kind == "silence" else self.handlers.get(node.kind)
                    if handler is None:
                        raise Conflict("No compatible local handler is installed for this node.")
                with tempfile.TemporaryDirectory(prefix="node-", dir=self.work_directory) as temporary:
                    destination = Path(temporary) / ("output" + node.extension)
                    metadata = handler(context, destination)
                    saved = self._handler_asset(context, metadata)
                    if saved is not None:
                        self._complete(context, saved.revision_id)
                        return True
                    if not isinstance(metadata, Mapping):
                        raise ValueError("The handler did not return measured output metadata.")
                    guard = (self.store._gain_file_write_guard() if type(self.store) is V3Store
                             and self.store._private_compiler == GAIN_EXEC_COMPILER else nullcontext())
                    # The private installer cannot slip between the initial
                    # read, retained blob link, short DB insert, and cleanup.
                    # No decoder or long SQLite writer runs under this guard.
                    with guard:
                        asset = self.assets.ingest(destination, asset_id=node.asset_id, kind=node.artifact_kind,
                            metadata=dict(metadata), provenance="synthetic_offline", producer_node_id=node.node_id,
                            producer_attempt_id=claim.attempt_id)
                    self._complete(context, asset.revision_id)
                return True
            except OperationAccepted as accepted:
                try:
                    self.store.accept_fixture(claim, accepted.receipt)
                except (ValueError, Conflict):
                    self.store.fail(claim, code="INVALID_RECEIPT")
                return True
            except OperationPending:
                # A poll cannot consume/create an attempt; retain the same receipt.
                if claim.state != "accepted":
                    self.store.fail(claim, code="INVALID_POLL_STATE")
                    return True
                self.store.accept_fixture(claim, claim.receipt)
                return False
            except AuthorityUnavailable:
                # A broken global fence stops the shared supervisor. Never
                # convert it into a local hold and continue other dispatches.
                raise
            except Exception as error:
                try:
                    if type(error) is PinnedSpeechWindowMismatch:
                        self.store.fail(claim, code=error.code, speech_window=error.window)
                    else:
                        self.store.fail(claim, code=getattr(error, "code", "LOCAL_PROCESSING_FAILED"))
                except Conflict:
                    # A fenced late worker must not change a newer claim even
                    # when reporting its own processing failure.
                    pass
                return True
        finally:
            os.close(fd)

    def run_until_idle(self, run_id: str | None = None, *, max_ticks=1000):
        if type(max_ticks) is not int or not 1 <= max_ticks <= 10000:
            raise ValueError("Use a bounded positive local tick limit.")
        ticks = 0
        while ticks < max_ticks and self.tick(run_id):
            ticks += 1
        return ticks

"""Private gain adapter for the immutable local V3 worker implementation."""
from ..db import Conflict
from .assets import AssetStore
from .private_gain_execution_revision import GAIN_EXEC_COMPILER, NORMALIZATION_COMPILER
from .private_gain_vault import existing_private_gain_assets, existing_private_gain_directory
from .store import V3Store
from .worker import Worker


class _PrivateGainWorkerAssets(AssetStore):
    def __init__(self, store):
        current = existing_private_gain_assets(store)
        self.store, self.root, self.directory = current.store, current.root, current.directory

    def ingest(self, source, **kwargs):
        if (self.store._private_compiler not in (GAIN_EXEC_COMPILER, NORMALIZATION_COMPILER)
                or not self.store._owns_private_gain_tick(self.store._private_compiler)):
            raise Conflict("The dedicated private gain worker is unavailable.")
        # The frozen AssetStore's copy, fsync, short row insert and failed
        # ingest cleanup cannot straddle a later app-authority installation.
        with self.store._gain_file_write_guard():
            return super().ingest(source, **kwargs)


class PrivateGainWorker(Worker):
    """Use normal claim/attempt mechanics, only in an enrolled gain vault."""

    def __init__(self, store, *, handlers=None):
        if (type(store) is not V3Store
                or store._private_compiler not in (GAIN_EXEC_COMPILER, NORMALIZATION_COMPILER)):
            raise Conflict("The dedicated private gain worker is unavailable.")
        if handlers is None:
            from .private_gain_execution import private_gain_execution_handlers

            handlers = private_gain_execution_handlers()
        self.compiler = store._private_compiler
        # The historical Worker constructor may create asset/work roots.
        # Initialize its exact local fields without using that constructor.
        self.store = store
        self.dispatch_guard = None
        self.handlers = dict(handlers)
        self.poll_handlers = {}
        if self.handlers.keys() != {"render", "verify"} or any(not callable(h) for h in self.handlers.values()):
            raise ValueError("Only trusted local gain Render and Verify handlers are supported.")
        self.assets = _PrivateGainWorkerAssets(store)
        self.work_directory = existing_private_gain_directory(store.root, "work")

    def tick(self, run_id=None):
        with self.store._private_gain_tick(self.compiler):
            return super().tick(run_id)

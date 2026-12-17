"""Dedicated instantiation of the frozen local worker for narrated dissolves."""
from ..db import Conflict
from .assets import AssetStore
from .private_gain_vault import existing_private_gain_assets, existing_private_gain_directory
from .private_narrated_dissolve_revision import NARRATED_DISSOLVE_COMPILER
from .store import V3Store
from .worker import Worker


class _TransitionAssets(AssetStore):
    def __init__(self, store):
        guarded = existing_private_gain_assets(store)
        self.store, self.root, self.directory = guarded.store, guarded.root, guarded.directory

    def ingest(self, source, **kwargs):
        if not self.store._owns_private_gain_tick(NARRATED_DISSOLVE_COMPILER):
            raise Conflict("The dedicated private narrated dissolve worker is unavailable.")
        with self.store._gain_file_write_guard():
            return super().ingest(source, **kwargs)


class PrivateNarratedDissolveWorker(Worker):
    """Use standard local claims without exposing this compiler to stock workers."""

    def __init__(self, store):
        from .private_narrated_dissolve_execution import private_narrated_dissolve_handlers

        if type(store) is not V3Store or store._private_compiler != NARRATED_DISSOLVE_COMPILER:
            raise Conflict("The dedicated private narrated dissolve worker is unavailable.")
        self.store = store
        self.dispatch_guard = None
        self.handlers = private_narrated_dissolve_handlers()
        self.poll_handlers = {}
        self.assets = _TransitionAssets(store)
        self.work_directory = existing_private_gain_directory(store.root, "work")

    def tick(self, run_id=None):
        with self.store._private_gain_tick(NARRATED_DISSOLVE_COMPILER):
            return super().tick(run_id)

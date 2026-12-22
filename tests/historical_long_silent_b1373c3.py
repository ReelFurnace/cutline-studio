"""Exact immediate predecessor read/claim/recovery components, only on disposable test data."""
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import importlib
import importlib.util
from pathlib import Path
import sys
from unittest.mock import patch

from native_server_compat import checked_retained_server

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/long_silent_predecessor_b1373c3"
ARCHIVE = {
    "speech_execution": "f1dc662be742a36e23af5b1e95615a95c721a736b04c446d6c64b31af0ac4076",
    "store": "df01566e8ecabe6f8c84cb5eea0ecae9a8ceb570118acaa3d9697297d76537d0",
    "motion_preview": "e22826e65ff99237e63c8c2b30fb32e07812eb06acf3850f78ac0d4f1eff9e40",
    "integration": "b4a8b4d00cfd26abf9a81f0175163fabe430e05f2302658f0f8ad5ddd5b3ea3c",
}
UNCHANGED = {
    "cutline/engine.py": "af10bf885377c54147277e9ebfbc20abea201877308bc3d4f9fce55a7519597b",
    "cutline/v3/api.py": "67b08a5989e875a9aa6407f0caf0dd6469fcba7f7c2c1495f3b38056a8e734dc",
    "cutline/v3/worker.py": "447ff5e827395a892b119b4f04c819a9c17f20caa97ecbaf9dca40c3478cbc74",
    "cutline/v3/execution.py": "0668d4105782cd49544a2de666f98c1277abe654287f050c0cf35fb220cbead7",
    "cutline/v3/asset_history.py": "1c3c162cba9dd920761037f0375b8ddfd08168b2087f6752e5d5ec19f6578fc0",
    "cutline/v3/render.py": "f8a446bd4192349ebb6967aae4dc4033a0a1600c949b555b319a576c8e944835",
}


@contextmanager
def predecessor_long_silent(case):
    """Exercise the exact b1373c3 queue boundary, not an arbitrary rollback image."""
    server_path = checked_retained_server(ROOT)
    for name, digest in UNCHANGED.items():
        case.assertEqual(sha256((ROOT / name).read_bytes()).hexdigest(), digest, name)
    for name, digest in ARCHIVE.items():
        case.assertEqual(sha256((FIXTURE / (name + ".py")).read_bytes()).hexdigest(), digest, name)
    api = importlib.import_module("cutline.v3.api")
    current_integration = importlib.import_module("cutline.v3.integration")
    with ExitStack() as patched:
        def load(name):
            qualified = "cutline.v3." + name
            spec = importlib.util.spec_from_file_location(qualified, FIXTURE / (name + ".py"))
            module = importlib.util.module_from_spec(spec)
            patched.enter_context(patch.dict(sys.modules, {qualified: module}))
            spec.loader.exec_module(module)
            return module

        reader = load("speech_execution")
        store = load("store")
        patched.enter_context(patch.object(api, "V3Store", store.V3Store))
        patched.enter_context(patch.object(api, "UnsupportedSavedRevision", store.UnsupportedSavedRevision))
        load("motion_preview")
        bridge = load("integration")
        case.assertIs(bridge.V3Store, store.V3Store)
        case.assertIs(store.read_supported_revision, reader.read_supported_revision)
        # The normal WSGI server object binds this package object at import;
        # route through the original bridge while leaving auth/HTTP handling exact.
        patched.enter_context(patch.object(current_integration, "api_for", bridge.api_for))
        # The mounted disposable Studio and its admission gate are unchanged
        # outside _dispatch, as checked above. Exercise the old WSGI handler
        # itself on that exact existing instance (no Store reopen or migration).
        qualified = "cutline._long_silent_predecessor_b1373c3_server"
        spec = importlib.util.spec_from_file_location(qualified, server_path)
        module = importlib.util.module_from_spec(spec)
        patched.enter_context(patch.dict(sys.modules, {qualified: module}))
        spec.loader.exec_module(module)
        case.assertIs(module.v3_integration.api_for, bridge.api_for)
        archived_dispatcher = module.Studio._dispatch.__get__(case.studio)
        patched.enter_context(patch.object(case.studio, "_dispatch", archived_dispatcher))
        yield bridge

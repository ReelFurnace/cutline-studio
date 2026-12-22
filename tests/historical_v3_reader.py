"""Bounded loader for exact, hash-pinned predecessor Python reader evidence.

Only disposable regression fixtures call this helper. It never selects a
deployment image or changes production imports outside its context manager.
"""
from contextlib import ExitStack, contextmanager
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import patch

from historical_director_policy import retained_source


ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = ROOT / "tests/fixtures/director_predecessor_cf460ca"


@contextmanager
def predecessor_modules(case):
    record = json.loads((PREDECESSOR / "sha256.json").read_text())
    case.assertEqual(record["commit"], "cf460ca6fecb66b89ab6065f825752e204fa2328")
    for name, entry in record["copied"].items():
        case.assertEqual(hashlib.sha256((PREDECESSOR / name).read_bytes()).hexdigest(), entry["sha256"])
    retained_engine = ROOT / "tests/fixtures/native_predecessor_b7dcab67/cutline/engine.py"
    retained_render = retained_source(ROOT, "cutline/v3/render.py", record["unchanged"]["cutline/v3/render.py"])
    retained_worker = retained_source(ROOT, "cutline/v3/worker.py", record["unchanged"]["cutline/v3/worker.py"])
    retained_review = retained_source(ROOT, "cutline/v3/review_service.py", record["unchanged"]["cutline/v3/review_service.py"])
    retained_assets = retained_source(ROOT, "cutline/v3/assets.py", record["unchanged"]["cutline/v3/assets.py"])
    for name, expected in record["unchanged"].items():
        source = retained_engine if name == "cutline/engine.py" else retained_source(ROOT, name, expected)
        case.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), expected,
                         "Preserve the actual predecessor dependency before extending compatibility: " + name)

    with ExitStack() as stack:
        def load(name, path, canonical=None):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            stack.enter_context(patch.dict(sys.modules, {name: module}))
            spec.loader.exec_module(module)
            if canonical:
                stack.enter_context(patch.dict(sys.modules, {canonical: module}))
            return module

        load("cutline._predecessor_engine", retained_engine, "cutline.engine")
        old_costing = load("cutline.v3._predecessor_costing", PREDECESSOR / "costing.py", "cutline.v3.costing")
        old_execution = load("cutline.v3._predecessor_execution", PREDECESSOR / "execution.py", "cutline.v3.execution")
        # The original store imports this module from its parent package;
        # both its constructor and its history checks require the original scope type.
        old_history = load("cutline.v3._predecessor_asset_history", ROOT / "cutline/v3/asset_history.py",
                           "cutline.v3.asset_history")
        stack.enter_context(patch.object(sys.modules["cutline.v3"], "asset_history", old_history, create=True))
        old_store = load("cutline.v3._predecessor_store", PREDECESSOR / "store.py", "cutline.v3.store")
        old_assets = load("cutline.v3._predecessor_assets", retained_assets, "cutline.v3.assets")
        stack.enter_context(patch.object(sys.modules["cutline.v3"], "assets", old_assets, create=True))
        load("cutline.v3._predecessor_timeline", PREDECESSOR / "timeline.py", "cutline.v3.timeline")
        # These hash-checked modules bind timeline functions or V3Store at
        # import time. Reload them before constructing the historical bridge.
        old_render = load("cutline.v3._predecessor_render", retained_render, "cutline.v3.render")
        old_review = load("cutline.v3._predecessor_review", retained_review, "cutline.v3.review_service")
        old_worker = load("cutline.v3._predecessor_worker", retained_worker, "cutline.v3.worker")
        api = load("cutline.v3._predecessor_api", PREDECESSOR / "api.py", "cutline.v3.api")
        integration = load("cutline.v3._predecessor_integration", PREDECESSOR / "integration.py")
        case.assertIs(api.BudgetLedger, old_costing.BudgetLedger)
        case.assertEqual(Path(sys.modules[api.BudgetLedger.__module__].__file__), PREDECESSOR / 'costing.py')
        case.assertIs(api.compile_execution, old_execution.compile_execution)
        case.assertIs(integration.TrustedScope, old_execution.TrustedScope)
        case.assertIs(old_history.TrustedScope, old_execution.TrustedScope)
        case.assertIs(old_store.asset_history, old_history)
        case.assertIs(api.V3Store, old_store.V3Store)
        case.assertIs(api.ReviewService, old_review.ReviewService)
        case.assertEqual(Path(old_assets.__file__), retained_assets)
        case.assertIs(api.AssetStore, old_assets.AssetStore)
        case.assertIs(old_review.AssetStore, old_assets.AssetStore)
        case.assertIs(old_review.AssetRevision, old_assets.AssetRevision)
        case.assertIs(old_worker.AssetStore, old_assets.AssetStore)
        case.assertIs(old_worker.AssetRevision, old_assets.AssetRevision)
        case.assertEqual(Path(old_review.__file__), retained_review)
        case.assertIs(integration.V3Store, old_store.V3Store)
        case.assertIs(integration.offline_handlers, old_render.offline_handlers)
        case.assertIs(integration.Worker, old_worker.Worker)
        case.assertEqual(Path(old_render.__file__), retained_render)
        case.assertEqual(Path(old_worker.__file__), retained_worker)
        case.assertEqual(Path(sys.modules[old_store.V3Store.__module__].__file__), PREDECESSOR / "store.py")
        yield api, integration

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


ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = ROOT / "tests/fixtures/director_predecessor_cf460ca"


@contextmanager
def predecessor_modules(case):
    record = json.loads((PREDECESSOR / "sha256.json").read_text())
    case.assertEqual(record["commit"], "cf460ca6fecb66b89ab6065f825752e204fa2328")
    for name, entry in record["copied"].items():
        case.assertEqual(hashlib.sha256((PREDECESSOR / name).read_bytes()).hexdigest(), entry["sha256"])
    for name, expected in record["unchanged"].items():
        case.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), expected,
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

        old_costing = load("cutline.v3._predecessor_costing", PREDECESSOR / "costing.py", "cutline.v3.costing")
        old_store = load("cutline.v3._predecessor_store", PREDECESSOR / "store.py", "cutline.v3.store")
        # These bytes are unchanged and hash-checked above. Reload modules that
        # bind V3Store at import time, so no modern constructor is substituted.
        load("cutline.v3._predecessor_review", ROOT / "cutline/v3/review_service.py", "cutline.v3.review_service")
        load("cutline.v3._predecessor_worker", ROOT / "cutline/v3/worker.py", "cutline.v3.worker")
        api = load("cutline.v3._predecessor_api", PREDECESSOR / "api.py", "cutline.v3.api")
        integration = load("cutline.v3._predecessor_integration", PREDECESSOR / "integration.py")
        case.assertIs(api.BudgetLedger, old_costing.BudgetLedger)
        case.assertEqual(Path(sys.modules[api.BudgetLedger.__module__].__file__), PREDECESSOR / 'costing.py')
        case.assertIs(api.V3Store, old_store.V3Store)
        case.assertIs(integration.V3Store, old_store.V3Store)
        case.assertEqual(Path(sys.modules[old_store.V3Store.__module__].__file__), PREDECESSOR / "store.py")
        yield api, integration

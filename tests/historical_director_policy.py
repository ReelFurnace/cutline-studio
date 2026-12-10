"""Exact pre-correction director/compiler policy for disposable offline tests.

This loader preserves canonical module names because the durable journal pins
those names along with source bytes. Callers explicitly bind any journal
references they need; production imports are restored on every context exit.
"""
from contextlib import ExitStack, contextmanager
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = ROOT / "tests/fixtures/director_policy_da5daf2"


@contextmanager
def predecessor_director_policy(case):
    record = json.loads((PREDECESSOR / "sha256.json").read_text())
    case.assertEqual(record["commit"], "da5daf2e9cab59117173eeb7daf9e979367faca8")
    case.assertEqual(set(record["copied"]), {"director.py", "execution.py"})
    for name, entry in record["copied"].items():
        case.assertEqual(entry["source"], "cutline/v3/" + name)
        case.assertEqual(hashlib.sha256((PREDECESSOR / name).read_bytes()).hexdigest(), entry["sha256"])
    for name, expected in record["unchanged"].items():
        case.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), expected,
                         "Preserve the original policy dependency before extending compatibility: " + name)

    package = importlib.import_module("cutline.v3")
    # Ensure both original package attributes exist before entering the bounded
    # replacements, including when this helper is the first policy test run.
    for name in ("director", "execution"):
        importlib.import_module("cutline.v3." + name)

    with ExitStack() as stack:
        modules = []
        for name in ("director", "execution"):
            canonical = "cutline.v3." + name
            path = PREDECESSOR / (name + ".py")
            spec = importlib.util.spec_from_file_location(canonical, path)
            module = importlib.util.module_from_spec(spec)
            stack.enter_context(patch.dict(sys.modules, {canonical: module}))
            stack.enter_context(patch.object(package, name, module))
            spec.loader.exec_module(module)
            case.assertEqual(module.__name__, canonical)
            case.assertEqual(Path(module.__file__), path)
            modules.append(module)
        yield tuple(modules)

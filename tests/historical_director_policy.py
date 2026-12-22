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
RETAINED = ROOT / "tests/fixtures/director_policy_958fac67"
PREVIEW_POLICY_SOURCES = {
    "cutline/v3/director.py": "0dea49d5abd30160e21d8a56ffef1d78cede06aa6a1823f97b0b8b666605a586",
    "cutline/v3/director_journal.py": "b0c45c42b1e9512a9eef11db99110450526ede35000b7bc409d2c87fe7982cfe",
}


PLAN_PREDECESSOR = {
    "cutline/v3/api.py": "91ce345960eb4d836b0c19421fce3ac5a5de318a1dd837c2ac45aed364ed8b01",
    "cutline/v3/costing.py": "533aa82d8d47282f7f55958c16e5f5185ec210ce367b65b97c0e7db54898866b",
}

SUGGESTION_PREDECESSOR = {
    "cutline/provider_settings.py": "c61cbb7ce79e800ebbdf4c232e65371bb971e7bbbb584ccdb0e44368df2f3e7e",
    "cutline/providers.py": "1cb07d1ad8ed6be45dfa5281cbb6ff245af443740a992dd82164bdf583b828d0",
    "cutline/suggestions.py": "192dcaa6e090db4299d6e7a0fc0e6f88de54c394b388c34be6b336ada1d8868e",
    "cutline/v3/integration.py": "da597679f3db3b791561422c871ab8c8092835f8c84c615cf48edc134b23fb0b"
}


MOTION_CAPABILITY_PREDECESSOR = {
    "cutline/v3/provider_adapters.py": "e7095361e5554f862be187c284ccc671900d00243a54e4671afb08459878b246",
}


def retained_source(root, name, digest):
    if (name == "cutline/v3/review_service.py"
            and digest == "d829f99b093a58892c9d518b1ef8183a3242a0fd5d6d70998a25d5343d51011d"):
        return root / "tests/fixtures/caption_predecessor_158d05c/review_service.py"
    if (name == "cutline/v3/render.py"
            and digest == "d9265eb3db2f5b2ab49170cabb3f00eae87c95e2b77003198d64f835d4fec4c4"):
        return root / "tests/fixtures/speech_predecessor_8fbcd1a/render.py"
    if (name == "cutline/v3/worker.py"
            and digest == "24193c049f09fbf15678d68fb3e8d905f123c035bb0363a644b752d3b263eeca"):
        return root / "tests/fixtures/receipt_predecessor_8fbcd1a/worker.py"
    if MOTION_CAPABILITY_PREDECESSOR.get(name) == digest:
        return root / "tests/fixtures/capability_predecessor_01dfea1c" / Path(name).name
    # Both native inventories and their recorded hashes stay byte-for-byte intact.
    if (name == "cutline/v3/assets.py"
            and digest == "3d9162101bb4d68e1985b018fdb0c86b256096b306407b6255c44740c1948c42"):
        return root / "tests/fixtures/native_predecessor_b7dcab67/cutline/v3/assets.py"
    if (name == "cutline/v3/director_execution.py"
            and digest == "bc48fd332b5d2689f799dd6aac05c3be7c3d83924fd3f7f6a3cc07f3dd8233bc"):
        return root / "tests/fixtures/native_predecessor_b7dcab67/cutline/v3/director_execution.py"
    if (name == "cutline/v3/timing_revisions.py"
            and digest == "471741f88b57f129f7a6b2df99dc748a06efdced6fa63ea8db85ebe693f96430"):
        return root / "tests/fixtures/native_predecessor_b7dcab67/cutline/v3/timing_revisions.py"
    if (name == "deploy/node404/deploy-cutline"
            and digest == "8c9bc3b8f116ffa02d4ddb7d7066a32948790c549fd7355d4bdda58ccdafdd9d"):
        return root / "tests/fixtures/native_predecessor_0bbfdb90/deploy-cutline"
    if (name == "cutline/v3/provider_http.py"
            and digest == "149b4575e600f2f2016ed03ce000eb9854aeac6f699547bf8370c25425aa01ff"):
        return root / "tests/fixtures/native_predecessor_08938497/provider_http.py"
    if SUGGESTION_PREDECESSOR.get(name) == digest:
        return root / "tests/fixtures/suggestion_predecessor_9d3fcd44" / Path(name).name
    if PLAN_PREDECESSOR.get(name) == digest:
        return root / "tests/fixtures/plan_predecessor_95c34ba3" / Path(name).name
    if PREVIEW_POLICY_SOURCES.get(name) == digest:
        return root / "tests/fixtures/director_policy_958fac67" / Path(name).name
    return root / name


@contextmanager
def predecessor_director_policy(case):
    record = json.loads((PREDECESSOR / "sha256.json").read_text())
    case.assertEqual(record["commit"], "da5daf2e9cab59117173eeb7daf9e979367faca8")
    case.assertEqual(set(record["copied"]), {"director.py", "execution.py"})
    for name, entry in record["copied"].items():
        case.assertEqual(entry["source"], "cutline/v3/" + name)
        case.assertEqual(hashlib.sha256((PREDECESSOR / name).read_bytes()).hexdigest(), entry["sha256"])
    for name, expected in record["unchanged"].items():
        case.assertEqual(hashlib.sha256(retained_source(ROOT, name, expected).read_bytes()).hexdigest(), expected,
                         "Preserve the original policy dependency before extending compatibility: " + name)

    with _load_modules(case, (("director", PREDECESSOR), ("execution", PREDECESSOR),
                              ("director_journal", RETAINED))) as modules:
        yield modules[:2]


@contextmanager
def pre_executable_policy(case):
    # 958fac67's exact journal/director plus its original remaining policy dependencies.
    for name, expected in {
        **PREVIEW_POLICY_SOURCES,
        "cutline/v3/execution.py": "0668d4105782cd49544a2de666f98c1277abe654287f050c0cf35fb220cbead7",
        "cutline/v3/manifest.py": "da4e7b653f81ad6bade9ca9cbb5b5f4cc343828fecbb80d38f48a7a746c98704",
        "cutline/v3/registry.py": "0124b6f93c090579208d8b0bcc4e37a94d236e24cc559958f6e0e1c943f2a762",
    }.items():
        case.assertEqual(hashlib.sha256(retained_source(ROOT, name, expected).read_bytes()).hexdigest(), expected)
    with _load_modules(case, (("director", RETAINED), ("director_journal", RETAINED))) as modules:
        yield modules[1]


@contextmanager
def _load_modules(case, selected):
    package = importlib.import_module("cutline.v3")
    for name, _ in selected:
        importlib.import_module("cutline.v3." + name)
    with ExitStack() as stack:
        modules = []
        for name, folder in selected:
            canonical = "cutline.v3." + name
            path = folder / (name + ".py")
            spec = importlib.util.spec_from_file_location(canonical, path)
            module = importlib.util.module_from_spec(spec)
            stack.enter_context(patch.dict(sys.modules, {canonical: module}))
            stack.enter_context(patch.object(package, name, module))
            spec.loader.exec_module(module)
            case.assertEqual(module.__name__, canonical)
            case.assertEqual(Path(module.__file__), path)
            modules.append(module)
        yield tuple(modules)

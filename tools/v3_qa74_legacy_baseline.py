"""Opt-in structural replay of exact historical Cutline, with a mock response boundary.

The archive must contain the public pinned cutline files. No git, provider,
user credentials, or other archive files are accessed by this command.
"""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / "tests/fixtures/v3_director"


def wire_hash(data):
    return sha256(json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


class Captured(Exception):
    """Stop at serialization of a request that cannot be executed."""


def run(archive):
    require(sys.flags.isolated and sys.dont_write_bytecode, "Use isolated Python: -I -B")
    require("cutline" not in sys.modules, "Use a fresh Python process")
    evidence = json.loads((ROOT / "qa74-offline-baseline-v1.json").read_bytes())
    corpus_raw = (ROOT / "corpus.json").read_bytes()
    require(sha256(corpus_raw).hexdigest() == evidence["corpus_sha256"], "Frozen corpus mismatch")
    cases = json.loads(corpus_raw)["cases"]
    known_names = {"__init__.py", "db.py", "media.py", "provider_settings.py", "providers.py", "schema.sql"}
    require(set(evidence["legacy_source_sha256"]) == known_names, "Unexpected archive modules")
    with TemporaryDirectory(prefix="cutline-historic-offline-") as td:
        work = Path(td)
        (work / "cutline").mkdir()
        for name, expected in evidence["legacy_source_sha256"].items():
            old = archive / "cutline" / name
            require(old.is_file() and not old.is_symlink() and old.stat().st_size <= 200_000, "Archive source layout mismatch")
            data = old.read_bytes()
            require(sha256(data).hexdigest() == expected, "Pinned legacy source mismatch")
            (work / "cutline" / name).write_bytes(data)

        def audit(event, _):
            if event.startswith("socket."):
                raise RuntimeError("Network disabled in structural replay")

        sys.addaudithook(audit)
        sys.path.insert(0, str(work))
        from cutline import providers
        from cutline.media import read_plan

        live = providers.Live(key=None)

        def script(topic, candidate, dest):
            requests = []

            def capture(endpoint, body, headers, **_):
                require(headers == {"x-goog-api-key": None}, "Unexpected credential at mock boundary")
                require(endpoint.endswith("/v1beta/models/gemini-3.8-flash:generateContent"), "Unexpected legacy endpoint")
                requests.append(body)
                if candidate is None:
                    raise Captured()
                return {"candidates": [{"content": {"parts": [{"text": json.dumps(candidate)}]}}]}

            with patch.object(providers, "json_body", capture):
                try:
                    live.script(dest, topic)
                except (Captured, providers.InvalidOutput):
                    require(not dest.exists(), "Rejected artifact unexpectedly retained")
            require(len(requests) == 1, "Legacy callback count mismatch")
            return requests[0], dest.is_file()

        compiled = unsupported = 0
        outcomes = []
        bottle = None
        for case, row in zip(cases, evidence["cases"], strict=True):
            require(case["id"] == row["id"], "Frozen brief order mismatch")
            legacy = row["legacy"]
            topic = case["brief"]["brief"]
            dest = work / (case["id"] + ".json")
            candidate = legacy.get("candidate")
            body, success = script(topic, candidate, dest)
            require(wire_hash(body) == legacy["request_sha256"], "Legacy request pin mismatch")
            require(success == (candidate is not None), "Legacy response disposition mismatch")
            outcome = {"id": case["id"], "status": legacy["status"],
                       "request_sha256": legacy["request_sha256"]}
            if success:
                output = read_plan(dest)
                require(len(output) == 4, "Compiled legacy shape mismatch")
                require(sha256(dest.read_bytes()).hexdigest() == legacy["compiled_sha256"], "Legacy output pin mismatch")
                require(wire_hash(candidate) == legacy["input_sha256"], "Authored input pin mismatch")
                if case["id"] == "product_bottle_30":
                    bottle = (topic, candidate)
                outcome.update(compiled_output=output, compiled_sha256=legacy["compiled_sha256"])
                compiled += 1
            else:
                require(legacy["status"] == "unsupported_by_archived_contract" and legacy["reason"],
                        "Unsupported brief lacks explicit disposition")
                outcome.update(compiled_output=None, reason=legacy["reason"])
                unsupported += 1
            outcomes.append(outcome)

        require(bottle is not None, "Missing matched positive control")
        topic, control = bottle
        for beats in (2, 3, 5, 7):
            bad = deepcopy(control)
            bad["beats"] = (bad["beats"] * 2)[:beats]
            _, accepted = script(topic, bad, work / f"non-four-{beats}.json")
            require(not accepted, "Archived planner accepted a non-four beat shape")
        bad = deepcopy(control)
        bad["beats"][3]["narration"] = ""
        _, accepted = script(topic, bad, work / "silent-fourth.json")
        require(not accepted, "Archived planner accepted a silent fourth narration beat")
        return {"legacy_commit": evidence["legacy_source_commit"], "briefs": compiled + unsupported,
                "authored_controls_compiled": compiled, "unsupported_no_comparison": unsupported,
                "archived_shape_negatives_rejected": 5, "provider_requests": 0,
                "provenance": "offline_exact_archived_compiler_mocked_provider_hand_authored_inputs"}, outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="Optional new local file for the 12 synthetic output rows")
    args = parser.parse_args()
    summary, rows = run(args.archive.resolve())
    if args.output:
        with args.output.open("x", encoding="utf-8") as dest:
            json.dump({**summary, "cases": rows}, dest, sort_keys=True, indent=2)
            dest.write("\n")
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()

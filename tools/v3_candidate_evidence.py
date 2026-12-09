"""Retain actual offline API/worker exports with an exact-source evidence index.

Run outside the checkout's output tree. This CLI uses synthetic media and denies
Python network access. Its integrity check is not a release approval or proof of
human viewing. CI provenance must still be checked by the release operator.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION, read_json
from cutline.v3.assets import AssetStore
from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import EXECUTION_SCHEMA, TrustedScope, canonical, compile_execution
from cutline.v3.registry import offline_profiles
from cutline.v3.integration import worker_factory
from cutline.v3.store import V3Store
from cutline.worker_supervisor import Supervisor
from tools.v3_render_fixture import SCRIPT, fixture_manifest

SCHEMA = "cutline.offline-evidence.v1"
CASES = (("two_silent", 2, True), ("four_narrated", 4, False), ("seven_narrated", 7, False))
FILES = ("manifest.json", "plan.json", "run.json", "timeline.json", "export.mp4", "captions.vtt", "verification.json")
MAX_FILE = 256 * 1024 * 1024
SHA = re.compile(r"[a-f0-9]{40}\Z")


class EvidenceError(Exception):
    """Safe, constant diagnostic; raw subprocess/HTTP errors are never output."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(root, *args):
    try:
        return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        raise EvidenceError("SOURCE_IDENTITY_UNAVAILABLE") from None


def source_identity(expected_commit, root=ROOT):
    root = Path(root).resolve()
    if not isinstance(expected_commit, str) or not SHA.fullmatch(expected_commit):
        raise EvidenceError("EXPECTED_COMMIT_REQUIRED")
    commit = git(root, "rev-parse", "HEAD").decode().strip()
    if commit != expected_commit:
        raise EvidenceError("CANDIDATE_CHANGED")
    if git(root, "status", "--porcelain", "--untracked-files=normal"):
        raise EvidenceError("SOURCE_CHECKOUT_DIRTY")
    components = {}
    committed = git(root, "ls-tree", "-rz", "--full-tree", commit).split(b"\0")
    for raw in committed:
        if not raw:
            continue
        header, raw_path = raw.split(b"\t", 1)
        mode, kind, blob = header.decode("ascii").split(" ")
        if kind != "blob" or mode not in ("100644", "100755") or not SHA.fullmatch(blob):
            raise EvidenceError("SOURCE_TREE_UNSUPPORTED")
        path = raw_path.decode("utf-8", "strict")
        target = root / path
        if target.is_symlink() or not target.is_file() or target.resolve() != target or not target.is_relative_to(root):
            raise EvidenceError("SOURCE_FILE_UNAVAILABLE")
        # Git's index can intentionally hide edits with assume-unchanged or
        # skip-worktree. Bind actual bytes and executable mode directly to the
        # named commit, independently of status/index freshness or filemode.
        with target.open("rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                raise EvidenceError("SOURCE_FILE_UNAVAILABLE")
            data = handle.read(MAX_FILE + 1)
        actual_mode = "100755" if info.st_mode & 0o111 else "100644"
        actual_blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if len(data) > MAX_FILE or actual_blob != blob or actual_mode != mode:
            raise EvidenceError("SOURCE_BYTES_OR_MODE_CHANGED")
        components[path] = digest(data)
    tracked = {raw.decode("utf-8", "strict") for raw in git(root, "ls-files", "-z").split(b"\0") if raw}
    if tracked != set(components) or git(root, "rev-parse", "HEAD").decode().strip() != commit:
        raise EvidenceError("SOURCE_INDEX_OR_HEAD_CHANGED")
    return {"commit": commit, "tree": git(root, "rev-parse", "HEAD^{tree}").decode().strip(),
            "components_sha256": digest(canonical(components).encode()), "components": components}


def write_new(path, data):
    with Path(path).open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def save_json(path, value):
    write_new(path, (canonical(value) + "\n").encode())


def file_record(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise EvidenceError("ARTIFACT_UNAVAILABLE")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or not 0 <= info.st_size <= MAX_FILE:
        raise EvidenceError("ARTIFACT_SIZE")
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            sha.update(block)
    return {"size_bytes": info.st_size, "sha256": sha.hexdigest()}


class Client:
    """Use the actual authenticated WSGI surface without a socket server."""
    def __init__(self, studio, password):
        self.studio = studio
        self.auth = "Basic " + base64.b64encode(("owner:" + password).encode()).decode()

    def request(self, path, data=None):
        raw = canonical(data or {}).encode()
        environ = {"PATH_INFO": path, "REQUEST_METHOD": "GET" if data is None else "POST",
            "QUERY_STRING": "", "HTTP_AUTHORIZATION": self.auth, "HTTP_HOST": "localhost",
            "wsgi.url_scheme": "http", "HTTP_X_CUTLINE_INTENT": "studio",
            "HTTP_X_CUTLINE_WORKSPACE": "default", "CONTENT_TYPE": "application/json",
            "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw)}
        metadata = []
        body = self.studio(environ, lambda status, fields: metadata.extend([int(status.split()[0]), dict(fields)]))
        if len(metadata) != 2 or metadata[0] not in (200, 201):
            close = getattr(body, "close", None)
            if close:
                close()
            raise EvidenceError("OFFLINE_API_HELD")
        return metadata, body

    def json(self, path, data=None):
        _, body = self.request(path, data)
        result = bytearray()
        try:
            for block in body:
                if len(result) + len(block) > 262144:
                    raise EvidenceError("API_REPORT_SIZE")
                result.extend(block)
        finally:
            close = getattr(body, "close", None)
            if close:
                close()
        return read_json(bytes(result))

    def download(self, url, path):
        metadata, body = self.request(url)
        size = 0
        try:
            with path.open("xb") as output:
                for block in body:
                    size += len(block)
                    if size > MAX_FILE:
                        raise EvidenceError("EXPORT_SIZE")
                    output.write(block)
                output.flush()
                os.fsync(output.fileno())
        finally:
            close = getattr(body, "close", None)
            if close:
                close()
        if str(size) != metadata[1].get("Content-Length"):
            raise EvidenceError("INCOMPLETE_EXPORT")


class StopAfterIdle:
    def __init__(self):
        self.stopped, self.checks = False, 0

    def is_set(self):
        self.checks += 1
        return self.stopped or self.checks > 1000

    def wait(self, seconds):
        self.stopped = True


def run_case(output, name, count, silent):
    case = output / name
    case.mkdir()
    with tempfile.TemporaryDirectory(prefix="cutline-evidence-work-") as temporary:
        work = Path(temporary)
        root = Store(work / "studio", allow_legacy_key=False)
        password = secrets.token_urlsafe(32)
        studio = Studio(root, password)
        client = Client(studio, password)
        measured = None if silent else synthesize_offline(SCRIPT, work / "planning.wav")
        manifest = fixture_manifest(count, speech_metadata=measured)
        save_json(case / "manifest.json", manifest)
        plan = client.json("/api/v3/plans", {"api_version": API_VERSION, "mode": "offline", "manifest": manifest})
        save_json(case / "plan.json", plan)
        admitted = client.json("/api/v3/runs", {"api_version": API_VERSION, "plan_id": plan["plan_id"],
            "request_id": "evidence-" + name, "confirmed_offline": True})
        supervisor = Supervisor(studio, engine_factory=worker_factory(studio))
        supervisor.serve(StopAfterIdle())
        run = client.json("/api/v3/runs/" + admitted["id"])
        save_json(case / "run.json", run)
        if supervisor.fatal_reason or run.get("state") != "review" or run.get("production_qualified") is not False:
            raise EvidenceError("WORKER_CASE_HELD")
        for label, filename in (("Clean video", "export.mp4"), ("Captions", "captions.vtt"), ("Technical evidence", "verification.json")):
            found = [item["url"] for item in run["exports"] if item["label"] == label]
            if len(found) != 1:
                raise EvidenceError("EXPORT_UNAVAILABLE")
            client.download(found[0], case / filename)
        store = V3Store(root, TrustedScope("owner", "default"))
        assets = AssetStore(store)
        timeline = assets.get(store.artifact_for_run(admitted["id"], "_timeline"))
        write_new(case / "timeline.json", assets.path(timeline, verify=True).read_bytes())
        with root.tx(False) as cx:
            charged = sum(cx.execute("SELECT count(*) FROM " + table).fetchone()[0]
                          for table in ("budget_records", "v3_spend_reservations", "account_suggestion_spend"))
        if charged:
            raise EvidenceError("OFFLINE_FINANCIAL_MUTATION")
        return {"id": name, "shots": count, "silent": silent, "run_id": admitted["id"],
                "execution_digest": plan["digest"], "duration_frames": 720,
                "files": {filename: file_record(case / filename) for filename in FILES}}


def checked_json(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 262144:
        raise EvidenceError("EVIDENCE_REPORT_SIZE")
    with path.open("rb") as handle:
        raw = handle.read(262145)
    if len(raw) > 262144:
        raise EvidenceError("EVIDENCE_REPORT_SIZE")
    return read_json(raw)


def verify_index(directory, identity):
    """Verify integrity against an independently obtained current source identity."""
    directory = Path(directory).absolute()
    if directory.is_symlink() or directory.resolve() != directory:
        raise EvidenceError("EVIDENCE_PATH")
    return _verify_report(directory, identity, checked_json(directory / "index.json"))


def _verify_report(directory, identity, index):
    """Validate all relationships before build can publish a passing index."""
    if (index.get("schema") != SCHEMA or index.get("source") != identity or index.get("outcome") != "pass"
            or index.get("production_qualified") is not False or type(index.get("provider_calls")) is not int
            or index.get("provider_calls") != 0
            or index.get("creative_status") != "not_reviewed" or index.get("provenance") != "synthetic_offline"):
        raise EvidenceError("EVIDENCE_IDENTITY_OR_GATE")
    cases = index.get("cases")
    if not isinstance(cases, list) or len(cases) != len(CASES):
        raise EvidenceError("CASE_SET_INCOMPLETE")
    for case, (name, count, silent) in zip(cases, CASES):
        if (not isinstance(case, dict) or
                (case.get("id"), case.get("shots"), case.get("silent"), case.get("duration_frames")) != (name, count, silent, 720)
                or type(case.get("silent")) is not bool or type(case.get("shots")) is not int
                or type(case.get("duration_frames")) is not int):
            raise EvidenceError("CASE_IDENTITY")
        folder = directory / name
        if folder.is_symlink() or set(case.get("files", {})) != set(FILES):
            raise EvidenceError("CASE_FILES_INCOMPLETE")
        for filename in FILES:
            if case["files"][filename] != file_record(folder / filename):
                raise EvidenceError("ARTIFACT_CHANGED")
        report = checked_json(folder / "verification.json")
        timeline = checked_json(folder / "timeline.json")
        manifest = checked_json(folder / "manifest.json")
        plan = checked_json(folder / "plan.json")
        run = checked_json(folder / "run.json")
        compilation = compile_execution(canonical(manifest), capabilities=offline_profiles(),
                                        scope=TrustedScope("owner", "default"))
        if not compilation.valid:
            raise EvidenceError("MANIFEST_COMPILATION")
        revision = compilation.revision
        cost = plan.get("cost", {})
        if (plan.get("api_version") != API_VERSION or run.get("api_version") != API_VERSION
                or run.get("execution_schema") != EXECUTION_SCHEMA
                or plan.get("digest") != revision.digest or case.get("execution_digest") != revision.digest
                or plan.get("revision_id") != revision.revision_id or run.get("revision_id") != revision.revision_id
                or plan.get("mode") != "offline" or run.get("mode") != "offline"
                or plan.get("provider_dispatch_authorized") is not False or run.get("provider_dispatch_authorized") is not False
                or plan.get("production_qualified") is not False or run.get("production_qualified") is not False
                or run.get("creative_quality") != "inconclusive"
                or any(type(cost.get(key)) is not int or cost[key] != 0 for key in ("provider_calls", "provider_charge_cents"))
                or cost.get("is_paid_quote") is not False
                or set(plan.get("holds", [])) != {"SYNTHETIC_MEDIA_ONLY", "CREATIVE_QUALITY_UNVERIFIED"}
                or run.get("timeline") != manifest["timeline"]
                or (not any(item["kind"] == "narration" for item in manifest["audio"])) != silent):
            raise EvidenceError("ARTIFACT_PROVENANCE")
        expected_nodes = [{"id": node.node_id, "kind": node.kind, "depends_on": list(node.dependencies)}
                          for node in revision.nodes]
        actual_nodes = run.get("nodes", [])
        if (plan.get("nodes") != expected_nodes or not isinstance(actual_nodes, list)
                or len(actual_nodes) != len(revision.nodes)
                or any(not isinstance(node, dict) or node.get("state") != "done" for node in actual_nodes)):
            raise EvidenceError("ARTIFACT_PROVENANCE")
        node_map = {node["node_id"]: node for node in actual_nodes}
        if set(node_map) != {node.node_id for node in revision.nodes}:
            raise EvidenceError("ARTIFACT_PROVENANCE")
        for node in revision.nodes:
            actual = node_map[node.node_id]
            if actual.get("kind") != node.kind or not re.fullmatch(r"asset_[a-f0-9]{32}", actual.get("asset_revision_id", "")):
                raise EvidenceError("ARTIFACT_PROVENANCE")
            if node.kind in ("video", "audio") and timeline.get("source_revisions", {}).get(node.asset_id) != actual["asset_revision_id"]:
                raise EvidenceError("ARTIFACT_PROVENANCE")
        if (report.get("technical_status") != "pass" or report.get("creative_status") != "not_reviewed"
                or report.get("artifact_sha256") != case["files"]["export.mp4"]["sha256"]
                or report.get("timeline_digest") != digest(canonical(timeline).encode())
                or report.get("source_hashes") != timeline.get("source_hashes")
                or report.get("source_revisions") != timeline.get("source_revisions")
                or report.get("video", {}).get("frame_count") != 720
                or timeline.get("duration_frames") != 720 or len(manifest.get("shots", [])) != count
                or run.get("id") != case.get("run_id") or run.get("state") != "review"):
            raise EvidenceError("ARTIFACT_PROVENANCE")
    return index


def build(output, expected_commit):
    identity = source_identity(expected_commit)
    output = Path(output).absolute()
    if output.is_relative_to(ROOT) or output.exists() or output.parent.resolve() != output.parent:
        raise EvidenceError("USE_NEW_EXTERNAL_OUTPUT_DIRECTORY")
    output.mkdir(mode=0o700)
    report = {"schema": SCHEMA, "source": identity, "created_at": datetime.now(timezone.utc).isoformat(),
        "outcome": "incomplete", "provenance": "synthetic_offline",
        "provider_calls": 0, "creative_status": "not_reviewed", "production_qualified": False, "cases": []}
    error = None
    name = "setup"
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {"PATH": os.environ.get("PATH", ""), "CUTLINE_V3_OFFLINE": "1"}, clear=True))
            stack.enter_context(patch("socket.socket", side_effect=EvidenceError("NETWORK_DENIED")))
            for name, count, silent in CASES:
                report["cases"].append(run_case(output, name, count, silent))
        if source_identity(expected_commit) != identity:
            raise EvidenceError("SOURCE_CHANGED_DURING_RUN")
        report["outcome"] = "pass"
        _verify_report(output, identity, report)
    except Exception as exc:
        report["outcome"] = "hold"
        report["failed_case"] = name
        report["error"] = str(exc) if isinstance(exc, EvidenceError) else "OFFLINE_CASE_FAILED"
        error = EvidenceError(report["error"])
    save_json(output / "index.json", report)
    if error:
        raise error
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = verify_index(args.output, source_identity(args.expected_commit)) if args.verify else build(args.output, args.expected_commit)
        print(json.dumps({"outcome": result["outcome"], "commit": result["source"]["commit"],
                          "cases": len(result["cases"]), "production_qualified": False}))
        return 0
    except Exception as error:
        print(json.dumps({"outcome": "hold", "code": str(error) if isinstance(error, EvidenceError) else "EVIDENCE_FAILED",
                          "production_qualified": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

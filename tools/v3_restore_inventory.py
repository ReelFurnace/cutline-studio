"""Bounded inventory and copy primitives for the owned offline restore fixture.

This is not a production restore entry point. The rehearsal supplies its sealed
catalog/schema contract, creates all paths, stops media writers, and supplies the
retained checkpoint digest. No constructor or schema migration runs during a
backup or restore. A restored copy is inspection-only until reconciliation.
"""
from contextlib import ExitStack, closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from cutline import budget_contract
from cutline.restore_gate import HOST_EPOCH, VOLUME_MARKER
from cutline.v3 import asset_history
from cutline.v3.execution import ExecutionRevision, TrustedScope, canonical, digest_json
from cutline.v3.store import V3Store
from cutline.v3.plan_admission import COMPARISON_FIXTURE
from cutline.db import Conflict

SCHEMA = "cutline.fixture-recovery.v1"
MAX_FILE = 256 * 1024 * 1024
MAX_BYTES = 8 * 1024 * 1024 * 1024
MAX_FILES, MAX_DATABASES, MAX_ROWS = 4096, 64, 50000
MAX_JSON, MAX_ROW = 32 * 1024 * 1024, 2 * 1024 * 1024
_ID = re.compile(r"[a-f0-9]{32}\Z")
LOCKS = frozenset(("worker.lock", "admission.lock", "account-budget.lock",
                  "budget-contract.lock", "v3-worker.lock", "v3-provider.lock",
                  "continuity-review.lock"))
EPOCHS = {"account-budget-v1": "1\n", "budget-contract-v1": "1\n", "asset-history-v1": "1\n"}
IMAGE_LABELS = {"io.reelfurnace.cutline.account-budget": "1", "io.reelfurnace.cutline.budget-contract": "1",
                "io.reelfurnace.cutline.asset-history": "1"}
PROTOCOL = "--require-asset-history-v1"


class RecoveryError(Exception):
    """Constant, nonsecret recovery diagnostic."""


def require(value, code):
    if not value:
        raise RecoveryError(code)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _path(root, relative):
    require(type(relative) is str and relative and not relative.startswith("/"), "INVALID_RELATIVE_PATH")
    candidate = Path(root) / relative
    require(all(part not in ("", ".", "..") for part in relative.split("/"))
            and candidate.resolve() == candidate and candidate.is_relative_to(root), "UNSAFE_PATH")
    return candidate


def file_record(path, *, maximum=MAX_FILE, destination=None):
    path = Path(path)
    require(path.resolve() == path, "UNSAFE_FILE")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as handle, ExitStack() as stack:
        before = os.fstat(handle.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 <= before.st_size <= maximum, "FILE_BOUNDARY")
        output = stack.enter_context(Path(destination).open("xb")) if destination else None
        sha, size = hashlib.sha256(), 0
        while block := handle.read(min(1024 * 1024, before.st_size - size + 1)):
            size += len(block)
            require(size <= before.st_size, "FILE_CHANGED")
            sha.update(block)
            if output:
                output.write(block)
        after = os.fstat(handle.fileno())
        require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                and size == before.st_size, "FILE_CHANGED")
        if output:
            output.flush()
            os.fsync(output.fileno())
    return {"size_bytes": size, "sha256": sha.hexdigest()}


def save_new(path, value):
    raw = (canonical(value) + "\n").encode()
    require(len(raw) <= MAX_JSON, "DOCUMENT_LIMIT")
    with Path(path).open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    fd = os.open(Path(path).parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_json(path):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "DUPLICATE_DOCUMENT_KEY")
            result[key] = value
        return result
    try:
        path = Path(path)
        require(path.resolve() == path, "UNSAFE_FILE")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as handle:
            before = os.fstat(handle.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_size <= MAX_JSON, "DOCUMENT_LIMIT")
            raw = handle.read(MAX_JSON + 1)
            after = os.fstat(handle.fileno())
            require((before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
                    (after.st_size, after.st_mtime_ns, after.st_ctime_ns) and len(raw) == before.st_size,
                    "DOCUMENT_CHANGED")
        require(len(raw) <= MAX_JSON, "DOCUMENT_LIMIT")
        return json.loads(raw, object_pairs_hook=pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(RecoveryError("INVALID_DOCUMENT")))
    except (ValueError, RecursionError, UnicodeError):
        raise RecoveryError("INVALID_DOCUMENT") from None


@contextmanager
def read_database(path):
    file_record(path)
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True, timeout=1)) as cx:
        cx.row_factory = sqlite3.Row
        cx.execute("PRAGMA query_only=ON")
        cx.execute("BEGIN")
        require(cx.execute("PRAGMA integrity_check").fetchall()[0][0] == "ok", "DATABASE_INTEGRITY")
        require(not cx.execute("PRAGMA foreign_key_check").fetchone(), "DATABASE_FOREIGN_KEY")
        yield cx


def _walk(root):
    root = Path(root)
    require(root.is_dir() and root.resolve() == root, "UNSAFE_ROOT")
    result = []
    for directory, subdirs, files in os.walk(root, followlinks=False):
        relative = Path(directory).relative_to(root)
        require(len(relative.parts) <= 8, "PATH_DEPTH_LIMIT")
        for name in sorted(subdirs):
            path = Path(directory) / name
            require(path.resolve() == path and not path.is_symlink(), "UNSAFE_DIRECTORY")
        for name in sorted(files):
            path = Path(directory) / name
            require(path.resolve() == path and not path.is_symlink(), "UNSAFE_FILE")
            result.append(path.relative_to(root).as_posix())
            require(len(result) <= MAX_FILES, "FILE_COUNT_LIMIT")
    return sorted(result)


def catalog(root):
    """Read the actual Tenants/Workspaces catalog without initializing anything."""
    root = Path(root)
    with read_database(root / "studio.sqlite3") as cx:
        members = [row[0] for row in cx.execute("SELECT id FROM initialized_account_store ORDER BY id")]
    require(len(members) <= MAX_DATABASES and all(_ID.fullmatch(x) for x in members), "ACCOUNT_CATALOG")
    records = []
    for account, account_path in (("owner", root), *((m, root / "members" / m) for m in members)):
        with read_database(account_path / "studio.sqlite3") as cx:
            require([tuple(row) for row in cx.execute("SELECT singleton,version FROM workspace_name_version")] == [(1, 1)], "CATALOG_VERSION")
            rows = list(cx.execute("SELECT id,name,revision FROM owner_workspaces ORDER BY id"))
        require(1 <= len(rows) <= 12 and sum(row[0] == "default" for row in rows) == 1, "WORKSPACE_CATALOG")
        for row in rows:
            wid = row[0]
            require(wid == "default" or _ID.fullmatch(wid), "WORKSPACE_ID")
            folder = account_path if wid == "default" else account_path / "owner-workspaces" / wid
            records.append({"account": account, "workspace": wid,
                            "directory": folder.relative_to(root).as_posix(),
                            "name": row[1], "name_revision": row[2]})
    require(len(records) <= MAX_DATABASES, "DATABASE_COUNT_LIMIT")
    expected = {(Path(row["directory"]) / "studio.sqlite3").as_posix() for row in records}
    observed = {x for x in _walk(root) if x.endswith(".sqlite3")}
    require(expected == observed, "CATALOG_DATABASE_MISMATCH")
    return sorted(records, key=lambda row: (row["account"], row["workspace"]))


def _schema(cx):
    return [tuple(row) for row in cx.execute(
        "SELECT name,type,tbl_name,sql FROM sqlite_master ORDER BY name")]


def _rows(cx):
    result = {}
    for (table,) in cx.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        require(re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", table), "TABLE_NAME")
        sha, count = hashlib.sha256(), 0
        for row in cx.execute('SELECT rowid AS physical_rowid,* FROM "' + table + '" ORDER BY rowid LIMIT ?', (MAX_ROWS + 1,)):
            count += 1
            raw = canonical(dict(row)).encode()
            require(count <= MAX_ROWS and len(raw) <= MAX_ROW, "ROW_LIMIT")
            sha.update(str(len(raw)).encode() + b":" + raw)
        result[table] = {"rows": count, "sha256": sha.hexdigest()}
    return result


class _GraphReader:
    """No Store constructor or migration: reuse only the read-only graph checks."""
    _read_revision = V3Store._read_revision
    _verified_graph_rows = V3Store._verified_graph_rows

    def __init__(self, scope):
        self.scope = scope


def _verify_ownership(cx, scope, assets):
    reader = _GraphReader(scope)
    for run in cx.execute("SELECT * FROM v3_runs"):
        try:
            rows = reader._verified_graph_rows(cx, run["id"])
            spec = {n.node_id: n for n in reader._read_revision(cx, run["id"]).nodes}
        except Conflict:
            raise RecoveryError("EXECUTION_IDENTITY_HOLD") from None
        for node in rows:
            if node["state"] != "done":
                continue
            asset = assets.get(node["asset_revision_id"])
            require(asset is not None, "NODE_ASSET_MISSING")
            item = spec[node["node_id"]]
            attempts = cx.execute("SELECT * FROM v3_attempts WHERE run_id=? AND node_id=? AND state='completed'",
                                  (run["id"], item.node_id)).fetchmany(2)
            require(len(attempts) == 1 and attempts[0]["asset_revision_id"] == asset["revision_id"]
                    and attempts[0]["revision_id"] == run["revision_id"] and asset["kind"] == item.artifact_kind,
                    "EXPORT_OWNER_MISMATCH")
            attempt = attempts[0]
            try:
                request = V3Store._materialize(cx, run, node, rows)
            except (Conflict, TypeError, ValueError):
                raise RecoveryError("EXPORT_OWNER_MISMATCH") from None
            require(attempt["request_digest"] == digest_json(request) and attempt["request_json"] == canonical(request),
                    "EXPORT_OWNER_MISMATCH")
            # A timing child consumes its parent's immutable source. It does
            # not own the producer attempt. Match both sides, not just the kind.
            if item.request.get("source_revision_id") is not None:
                require(item.kind in ("video", "audio") and item.request["source_revision_id"] == asset["revision_id"],
                        "EXPORT_OWNER_MISMATCH")
                producer = cx.execute("SELECT 1 FROM v3_attempts a JOIN v3_nodes n ON n.run_id=a.run_id "
                                      "AND n.node_id=a.node_id WHERE a.id=? AND a.node_id=? AND a.state='completed' "
                                      "AND n.state='done' AND a.asset_revision_id=? AND n.asset_revision_id=a.asset_revision_id",
                                      (asset["producer_attempt_id"], asset["producer_node_id"], asset["revision_id"])).fetchone()
                require(producer and asset["producer_attempt_id"] != attempt["id"], "EXPORT_OWNER_MISMATCH")
            else:
                require(asset["producer_attempt_id"] == attempt["id"] and asset["producer_node_id"] == item.node_id
                        and asset["asset_id"] == item.asset_id, "EXPORT_OWNER_MISMATCH")


def _fixture_custody(cx, scope, rid, fingerprint):
    """Hash the exact synthetic purchase set *after* a trusted saved_offer check.

    No real BYOK pin can inherit this exception. This is a checkpoint of
    immutable approval inputs; mutable receipts are fenced separately.
    """
    rows = [dict(r) for r in cx.execute(
        "SELECT attempt_id,scope,run_id,revision_id,request_digest,quote_digest,quote_json,credential_version,"
        "provider_model,authorized_cents,run_cap_cents FROM v3_spend_reservations WHERE run_id=? ORDER BY attempt_id",
        (rid,))]
    require(rows and all(r["scope"] == scope and r["credential_version"] == COMPARISON_FIXTURE.credential_version
                         and r["attempt_id"].startswith("cohort:v1:") for r in rows)
            and cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='plan_reserved' AND detail=?",
                           (rid, fingerprint)).fetchone(), "SYNTHETIC_PLAN_HOLD")
    if cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v3_provider_attempts'").fetchone():
        require(not cx.execute("SELECT 1 FROM v3_provider_attempts a JOIN v3_spend_reservations r "
                               "ON r.attempt_id=a.attempt_id WHERE r.run_id=?", (rid,)).fetchone(), "SYNTHETIC_PLAN_HOLD")
    return digest(rows)


def seal_contract(root, *, synthetic_plans=()):
    """Called only after this tool creates/bootstrap its own synthetic fixture."""
    records = catalog(root)
    schemas, cohorts = {}, {}
    for row in records:
        folder = Path(root) / row["directory"]
        with read_database(folder / "studio.sqlite3") as cx:
            budget_contract.validate(cx, folder)
            schemas[row["directory"]] = digest(_schema(cx))
            for service, rid in synthetic_plans:
                if service.graph.scope != TrustedScope(row["account"], row["workspace"]):
                    continue
                require(service.schedule == COMPARISON_FIXTURE and service.graph.legacy.db == folder / "studio.sqlite3",
                        "SYNTHETIC_PLAN_HOLD")
                offer = service.saved_offer(rid)
                scope = row["account"] + "/" + row["workspace"]
                cohorts.setdefault(row["directory"], {})[rid] = {
                    "approval": offer.fingerprint, "custody": _fixture_custody(cx, scope, rid, offer.fingerprint)}
    require(sum(map(len, cohorts.values())) == len(synthetic_plans), "SYNTHETIC_PLAN_HOLD")
    return {"schema_version": SCHEMA, "catalog": records, "schema_digests": schemas, "synthetic_plans": cohorts,
            "required_image_labels": dict(IMAGE_LABELS), "protected_epochs": dict(EPOCHS)}


def create_fixture_controls(directory):
    directory = Path(directory)
    directory.mkdir(mode=0o700, exist_ok=False)
    for name in ("admission.lock", "release.lock"):
        (directory / name).touch(mode=0o600, exist_ok=False)
    for name, value in {**EPOCHS, "paid-activation-required-v1": "1\n", "helper-protocol": PROTOCOL + "\n"}.items():
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(value.encode())
            handle.flush()
            os.fsync(handle.fileno())


def validate_fixture_controls(directory, contract, image_labels):
    """Inert synthetic host controls, deliberately outside every data copy.

    This checks the protocol/epoch/capability values of the current helper. It
    does not claim root ownership, image provenance or host installation.
    """
    require(contract["required_image_labels"] == IMAGE_LABELS and contract["protected_epochs"] == EPOCHS,
            "UNSUPPORTED_RECOVERY_EPOCH")
    require(type(image_labels) is dict and all(image_labels.get(k) == v for k, v in IMAGE_LABELS.items()),
            "INCOMPATIBLE_RECOVERY_IMAGE")
    for name, value in {**EPOCHS, "paid-activation-required-v1": "1\n", "helper-protocol": PROTOCOL + "\n"}.items():
        path = _path(Path(directory), name)
        require(file_record(path, maximum=100) == {"size_bytes": len(value), "sha256": hashlib.sha256(value.encode()).hexdigest()},
                "PROTECTED_EPOCH_HOLD")
    return {"epochs": dict(EPOCHS), "helper_protocol": PROTOCOL, "paid_dispatch": False,
            "production_host_ownership_checked": False}


def _resource(path, *, directory=False):
    item = path.lstat()
    require(path.resolve() == path and (stat.S_ISDIR(item.st_mode) if directory else stat.S_ISREG(item.st_mode))
            and item.st_uid == os.geteuid() and not item.st_mode & 0o022, "RESTORE_RESOURCE_CHANGED")
    return [item.st_dev, item.st_ino]


@contextmanager
def restore_exclusion(controls):
    """Same lock order as the release helper, never the authority to start it."""
    controls = Path(controls)
    with ExitStack() as locks:
        resources = {"controls": _resource(controls, directory=True)}
        for name in ("release.lock", "admission.lock"):
            path = controls / name
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            locks.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RecoveryError("RESTORE_BUSY") from None
            item = os.fstat(fd)
            resources[name] = [item.st_dev, item.st_ino]

        active = True
        def validate():
            require(active, "RESTORE_LEASE_ENDED")
            require(resources["controls"] == _resource(controls, directory=True)
                    and all(resources[n] == _resource(controls / n) for n in ("release.lock", "admission.lock")),
                    "RESTORE_RESOURCE_CHANGED")
            return resources

        try:
            validate()
            yield validate
            validate()
        finally:
            active = False


def _epoch(snapshot, lease):
    return {"schema_version": "cutline.offline-restore-epoch.v1", "snapshot": snapshot,
            "resources": lease(), "dispatch_held": True}


def _volume(data, epoch_digest):
    return {"schema_version": "cutline.offline-restore-volume.v1", "epoch_sha256": epoch_digest,
            "volume": _resource(data, directory=True), "dispatch_held": True}


def check_enrollment(controls, data, snapshot, lease):
    # No inference of authority from a data backup. Neither side is a pass
    # for service launch, even when all records match.
    epoch = _epoch(snapshot, lease)
    require(epoch["resources"]["controls"] == _resource(Path(controls), directory=True),
            "RESTORE_RESOURCE_CHANGED")
    require(digest(read_json(Path(controls) / HOST_EPOCH)) == digest(epoch)
            and digest(read_json(data / VOLUME_MARKER)) == digest(_volume(data, digest(epoch))),
            "RESTORE_ENROLLMENT_MISMATCH")


def inventory(root, contract):
    root = Path(root)
    require(contract.get("schema_version") == SCHEMA, "RECOVERY_CONTRACT_VERSION")
    records = catalog(root)
    require(records == contract["catalog"], "CATALOG_CHANGED")
    databases, artifacts, exports = [], [], []
    database_bytes = 0
    for row in records:
        directory = row["directory"]
        folder = root / directory
        with read_database(folder / "studio.sqlite3") as cx:
            require(digest(_schema(cx)) == contract["schema_digests"][directory], "SCHEMA_COMPATIBILITY_HOLD")
            budget_contract.validate(cx, folder)
            tables = {x[0] for x in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "v3_workspace" in tables:
                scope = TrustedScope(row["account"], row["workspace"])
                asset_history.validate_constructor(cx, scope)
                for saved in cx.execute("SELECT document,digest FROM v3_execution_revisions"):
                    revision = ExecutionRevision.from_dict(json.loads(saved[0]))
                    require(revision.scope == scope and revision.digest == saved[1], "EXECUTION_IDENTITY_HOLD")
                assets = {a["revision_id"]: dict(a) for a in cx.execute("SELECT * FROM v3_assets")}
                for asset in assets.values():
                    asset_history._file_digest(folder, asset)
                    artifacts.append({"directory": directory, "kind": "v3", "revision_id": asset["revision_id"],
                                      "path": asset["relative_path"], "sha256": asset["sha256"], "size_bytes": asset["size_bytes"]})
                _verify_ownership(cx, scope, assets)
                for node in cx.execute("SELECT * FROM v3_nodes WHERE state='done'"):
                    asset = assets.get(node["asset_revision_id"])
                    if node["kind"] == "render":
                        exports.append({"directory": directory, "kind": "v3", "run_id": node["run_id"],
                                        "revision_id": asset["revision_id"], "path": asset["relative_path"], "sha256": asset["sha256"]})
            for step in cx.execute("SELECT * FROM steps WHERE state='done'"):
                require(type(step["artifact"]) is str and Path(step["artifact"]).name == step["artifact"], "LEGACY_ARTIFACT_NAME")
                path = _path(folder, step["run_id"] + "/" + step["artifact"])
                artifact = {"directory": directory, "kind": "legacy", "run_id": step["run_id"], "step": step["name"],
                            "path": path.relative_to(folder).as_posix(), **file_record(path)}
                artifacts.append(artifact)
                if step["name"] == "export":
                    exports.append(artifact)
            pins = [dict(r) for r in cx.execute("SELECT id,mode,provider_key_version,provider_models,manifest FROM runs ORDER BY id")]
            versions = {r[0] for r in cx.execute("SELECT id FROM cutline_provider_versions")}
            require(all(r["provider_key_version"] in versions for r in pins if r["mode"] == "live"), "ORIGINAL_PIN_UNAVAILABLE")
            synthetic = contract.get("synthetic_plans", {}).get(directory, {})
            for rid, proof in synthetic.items():
                require(_fixture_custody(cx, row["account"] + "/" + row["workspace"], rid, proof["approval"])
                        == proof["custody"], "SYNTHETIC_PLAN_HOLD")
            require(all(rid in synthetic or pin in versions for rid, pin in cx.execute(
                "SELECT run_id,credential_version FROM v3_spend_reservations")), "ORIGINAL_V3_PIN_UNAVAILABLE")
            if "admission_authority" in tables:
                require([tuple(r) for r in cx.execute("SELECT singleton,version,ready FROM admission_authority")] == [(1, 1, 1)], "ADMISSION_AUTHORITY_HOLD")
            exposure = cx.execute("SELECT coalesce(sum(ceiling),0) FROM all_exposure").fetchone()[0]
            suggestions = cx.execute("SELECT coalesce(sum(ceiling),0) FROM account_suggestion_spend").fetchone()[0]
            measured_db = cx.execute("PRAGMA page_count").fetchone()[0] * cx.execute("PRAGMA page_size").fetchone()[0]
            require(0 < measured_db <= MAX_FILE, "DATABASE_SIZE_LIMIT")
            database_bytes += measured_db
            databases.append({"directory": directory, "schema_sha256": digest(_schema(cx)), "tables": _rows(cx),
                              "legacy_pin_manifest_sha256": digest(pins), "exposure_cents": exposure,
                              "suggestion_exposure_cents": suggestions, "database_bytes": measured_db})
    db_paths = {(Path(r["directory"]) / "studio.sqlite3").as_posix() for r in records}
    ignored = db_paths | {path + suffix for path in db_paths for suffix in ("-wal", "-shm", "-journal")}
    files, total = [], 0
    for relative in _walk(root):
        if relative == VOLUME_MARKER:
            # This separately paired hold is created before any payload is
            # copied. It is not part of the source snapshot's media inventory.
            marker = read_json(root / relative)
            require(type(marker) is dict and type(marker.get("epoch_sha256")) is str
                    and re.fullmatch("[0-9a-f]{64}", marker["epoch_sha256"])
                    and digest(marker) == digest(_volume(root, marker["epoch_sha256"])),
                    "RESTORE_ENROLLMENT_MISMATCH")
            continue
        if relative in ignored or Path(relative).name in LOCKS:
            continue
        info = file_record(_path(root, relative))
        total += info["size_bytes"]
        require(total + database_bytes <= MAX_BYTES, "INVENTORY_BYTE_LIMIT")
        files.append({"path": relative, **info})
    return {"schema_version": SCHEMA, "contract_sha256": digest(contract), "catalog": records,
            "databases": databases, "files": files, "artifacts": artifacts, "exports": exports,
            "artifact_bytes": total, "database_bytes": database_bytes, "provider_dispatch_authorized": False}


@contextmanager
def snapshot_fence(root, contract):
    """Freeze all owned fixture databases; pending external acknowledgements may follow."""
    with ExitStack() as stack:
        accounts = {row["account"] for row in contract["catalog"]}
        locks = [Path(root) / "worker.lock", Path(root) / "admission.lock"]
        locks += [Path(root) / ("." if account == "owner" else "members/" + account) / "account-budget.lock" for account in sorted(accounts)]
        for path in locks:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            stack.callback(os.close, fd)
            require(stat.S_ISREG(os.fstat(fd).st_mode), "SNAPSHOT_LOCK_TYPE")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RecoveryError("SNAPSHOT_BUSY") from None
        for row in contract["catalog"]:
            path = Path(root) / row["directory"] / "studio.sqlite3"
            cx = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)
            stack.callback(cx.close)
            try:
                cx.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                raise RecoveryError("SNAPSHOT_WRITER_BUSY") from None
        yield


def backup(root, destination, contract, *, checkpoint=lambda _: None):
    require(not os.path.lexists(Path(root) / VOLUME_MARKER), "HELD_VOLUME_BACKUP_FORBIDDEN")
    start = time.perf_counter()
    destination = Path(destination)
    destination.mkdir(mode=0o700, exist_ok=False)
    data = destination / "data"
    data.mkdir(mode=0o700)
    with snapshot_fence(root, contract):
        before = inventory(root, contract)
        for index, row in enumerate(contract["catalog"]):
            folder = data / row["directory"]
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            source = Path(root) / row["directory"] / "studio.sqlite3"
            with read_database(source) as original, closing(sqlite3.connect(folder / "studio.sqlite3")) as copied:
                deadline = time.monotonic() + 30
                def progress(status, remaining, total):
                    require(time.monotonic() < deadline and total * 65536 <= MAX_BYTES, "BACKUP_RESOURCE_LIMIT")
                original.backup(copied, pages=128, progress=progress, sleep=0.01)
            checkpoint("database:" + str(index))
        for entry in before["files"]:
            target = _path(data, entry["path"])
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            require(file_record(_path(root, entry["path"]), destination=target) == {k: entry[k] for k in ("size_bytes", "sha256")}, "BACKUP_FILE_CHANGED")
        require(inventory(root, contract) == before and inventory(data, contract) == before, "BACKUP_BOUNDARY_CHANGED")
    payload = [{"path": p, **file_record(_path(data, p))} for p in _walk(data) if not p.endswith(("-wal", "-shm", "-journal"))]
    manifest = {"schema_version": SCHEMA, "contract": contract, "inventory": before, "payload": payload,
                "dispatch_held": True, "snapshot_kind": "isolated_fixture_sqlite_backup"}
    checkpoint("before_manifest")
    save_new(destination / "manifest.json", manifest)
    return {"manifest_sha256": digest(manifest), "inventory_sha256": digest(before),
            "seconds": time.perf_counter() - start, "databases": len(before["databases"]), "files": len(payload)}


def verify_backup(snapshot, expected_digest, contract):
    snapshot = Path(snapshot)
    manifest = read_json(snapshot / "manifest.json")
    require(digest(manifest) == expected_digest and manifest.get("schema_version") == SCHEMA
            and manifest.get("contract") == contract and manifest.get("dispatch_held") is True, "BACKUP_MANIFEST_MISMATCH")
    data = snapshot / "data"
    payload = manifest["payload"]
    require(type(payload) is list and len(payload) <= MAX_FILES, "BACKUP_PAYLOAD_LIMIT")
    require(sum(entry["size_bytes"] for entry in payload) <= MAX_BYTES, "BACKUP_BYTE_LIMIT")
    expected = [entry["path"] for entry in payload]
    observed = [p for p in _walk(data) if not p.endswith(("-wal", "-shm", "-journal"))]
    require(sorted(expected) == observed and len(set(expected)) == len(expected), "BACKUP_PAYLOAD_MISMATCH")
    for entry in payload:
        require(file_record(_path(data, entry["path"])) == {k: entry[k] for k in ("size_bytes", "sha256")}, "BACKUP_FILE_CORRUPT")
    require(inventory(data, contract) == manifest["inventory"], "BACKUP_LOGICAL_MISMATCH")
    return manifest


def verify_restore_evidence(restored, expected_digest, contract):
    """Bind completion markers to the retained snapshot before any replay.

    The checkpoint inventory describes the verified restore boundary. Current
    rows may have advanced through an interrupted receipt replay, so callers
    validate current inventory and each supported replay transition separately.
    """
    restored = Path(restored)
    try:
        hold = read_json(restored / "RESTORE_HOLD.json")
        verified = read_json(restored / "verified.json")
        manifest = read_json(restored / "snapshot-manifest.json")
    except FileNotFoundError:
        raise RecoveryError("RESTORE_NOT_VERIFIED") from None
    require(type(manifest) is dict and digest(manifest) == expected_digest
            and manifest.get("schema_version") == SCHEMA and manifest.get("contract") == contract
            and manifest.get("dispatch_held") is True and type(manifest.get("inventory")) is dict,
            "RESTORE_EVIDENCE_MISMATCH")
    require(type(hold) is dict and set(hold) == {"schema_version", "snapshot", "provider_dispatch_authorized"}
            and hold["schema_version"] == SCHEMA and hold["snapshot"] == expected_digest
            and hold["provider_dispatch_authorized"] is False, "RESTORE_EVIDENCE_MISMATCH")
    require(type(verified) is dict and set(verified) == {"schema_version", "snapshot", "inventory_sha256", "dispatch_held"}
            and verified["schema_version"] == SCHEMA and verified["snapshot"] == expected_digest
            and verified["inventory_sha256"] == digest(manifest["inventory"])
            and verified["dispatch_held"] is True, "RESTORE_EVIDENCE_MISMATCH")
    return manifest["inventory"]


def restore(snapshot, destination, expected_digest, contract, *, controls, image_labels, checkpoint=lambda _: None):
    controls, destination = Path(controls), Path(destination)
    require(destination.resolve() == destination and controls.resolve() == controls
            and not controls.is_relative_to(Path(snapshot).resolve())
            and not controls.is_relative_to(destination) and not destination.is_relative_to(controls),
            "EPOCH_INSIDE_RESTORED_DATA")
    with restore_exclusion(controls) as lease:
        return _restore_locked(snapshot, destination, expected_digest, contract, controls, image_labels,
                               checkpoint, lease)


def _restore_locked(snapshot, destination, expected_digest, contract, controls, image_labels, checkpoint, lease):
    start = time.perf_counter()
    validate_fixture_controls(controls, contract, image_labels)
    manifest = verify_backup(snapshot, expected_digest, contract)
    epoch = _epoch(expected_digest, lease)
    external = controls / HOST_EPOCH
    if os.path.lexists(external):
        require(digest(read_json(external)) == digest(epoch), "RESTORE_ENROLLMENT_MISMATCH")
    else:
        save_new(external, epoch)
    checkpoint("external_epoch")
    lease()
    destination.mkdir(mode=0o700, exist_ok=False)
    # Partial copies remain unmistakably held; successful verification does not
    # remove this marker or grant any worker/provider authority.
    save_new(destination / "RESTORE_HOLD.json", {"schema_version": SCHEMA, "snapshot": expected_digest,
                                                "provider_dispatch_authorized": False})
    data = destination / "data"
    data.mkdir(mode=0o700)
    save_new(data / VOLUME_MARKER, _volume(data, digest(epoch)))
    checkpoint("volume_hold")
    check_enrollment(controls, data, expected_digest, lease)
    for index, entry in enumerate(manifest["payload"]):
        target = _path(data, entry["path"])
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(file_record(_path(Path(snapshot) / "data", entry["path"]), destination=target) ==
                {k: entry[k] for k in ("size_bytes", "sha256")}, "RESTORE_FILE_CHANGED")
        checkpoint("file:" + str(index))
        lease()
    validate_fixture_controls(controls, contract, image_labels)
    check_enrollment(controls, data, expected_digest, lease)
    require(inventory(data, contract) == manifest["inventory"], "RESTORE_INVENTORY_MISMATCH")
    save_new(destination / "snapshot-manifest.json", manifest)
    save_new(destination / "verified.json", {"schema_version": SCHEMA, "snapshot": expected_digest,
                                            "inventory_sha256": digest(manifest["inventory"]), "dispatch_held": True})
    return {"seconds": time.perf_counter() - start, "inventory_sha256": digest(manifest["inventory"]),
            "restore_epoch_sha256": digest(epoch), "volume_hold_sha256": digest(_volume(data, digest(epoch))),
            "dispatch_held": True}

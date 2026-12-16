#!/usr/bin/python3 -I
"""Root-owned Cutline-only deployment entrypoint; never executes repository code on node404."""
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from contextlib import contextmanager
import stat
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, build_opener

DOCKER = "/usr/bin/docker"
BASE = Path("/opt/cutline-studio")
CONFIG = BASE / "production"
REGISTRY = "ghcr.io/reelfurnace/cutline-studio"
CONTAINER = "cutline-studio-studio-1"
VOLUME = "cutline-studio_studio_data"
ORIGIN = "http://127.0.0.1:8078"
GATE_TARGET = "/run/cutline-admission.lock"
GATE_LABEL = "io.reelfurnace.cutline.admission-lock"
ACCOUNT_BUDGET_LABEL = "io.reelfurnace.cutline.account-budget"
ACCOUNT_BUDGET_PROTOCOL = "--require-account-budget-v1"
ACCOUNT_BUDGET_MARKER = "account-budget-v1"
BUDGET_CONTRACT_LABEL = "io.reelfurnace.cutline.budget-contract"
BUDGET_CONTRACT_PROTOCOL = "--require-budget-contract-v1"
BUDGET_CONTRACT_MARKER = "budget-contract-v1"
ASSET_HISTORY_LABEL = "io.reelfurnace.cutline.asset-history"
ASSET_HISTORY_PROTOCOL = "--require-asset-history-v1"
ASSET_HISTORY_MARKER = "asset-history-v1"
PAID_ACTIVATION_MARKER = "paid-activation-required-v1"
REVIEW_SCHEMA_FINGERPRINT = "b3c306052e586be0cb1aa3a70c946edb62fe67990e3dc3613398377838255f04"
ASSET_HISTORY_FINGERPRINT = "84743db8db8dfb6554367274522ede50cea61169752f297d62fb2b540f82a4da"
DIRECTOR_SCHEMA_FINGERPRINT = "57ee85bb4c15ae69892b9ffb1c19ab5df0dc903dad5986cddcd9b9f57c016d5c"
TIMING_SCHEMA_FINGERPRINT = "9b4b9dec592efed9a6d285be93d89a0918e4c9da7ce703d3981fdea466120f37"
PAID_OFF = {
    "CUTLINE_ENABLE_LIVE": "0",
    "CUTLINE_PUBLIC_LIVE": "0",
    "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0",
}
ENV = {"PATH": "/usr/bin:/bin", "HOME": "/root", "LANG": "C.UTF-8"}
SHA = re.compile(r"[a-f0-9]{40}")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
LOCAL = re.compile(r"cutline-studio-studio:release-[a-f0-9]{7,40}")
FLAGS = {"CUTLINE_PUBLIC_SIGNUP", "CUTLINE_PUBLIC_LIVE", "CUTLINE_ENABLE_TOPIC_SUGGESTIONS"}


def invoke(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=kwargs.pop("timeout", 90), env=ENV, **kwargs)


def output(*args):
    return invoke(*args, stdout=subprocess.PIPE, text=True).stdout.strip()


def protected(path):
    if path.is_symlink():
        raise RuntimeError("Production configuration cannot be a symlink.")
    st = path.stat()
    if st.st_uid != 0 or st.st_mode & 0o022:
        raise RuntimeError("Production configuration must be root-owned and not group/world-writable.")
    return path


def image_allowed(image):
    return bool(LOCAL.fullmatch(image) or (
        image.startswith(REGISTRY + "@") and DIGEST.fullmatch(image[len(REGISTRY) + 1:])
    ))


def runtime_config():
    cfg = json.loads(protected(CONFIG / "runtime.json").read_text())
    if not isinstance(cfg, dict) or set(cfg) != FLAGS or any(v not in ("0", "1") for v in cfg.values()):
        raise RuntimeError("Pin the three rollout flags in production/runtime.json.")
    return cfg


def write_production_file(path, contents):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(contents)
            file.flush()
            os.fsync(file.fileno())
            os.replace(tmp, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            tmp.unlink(missing_ok=True)


def account_budget_activated():
    marker = CONFIG / ACCOUNT_BUDGET_MARKER
    if not os.path.lexists(marker):
        return False
    if not protected(marker).is_file() or marker.read_text() != "1\n":
        raise RuntimeError("Invalid account-wide budget activation marker.")
    return True


def budget_contract_activated():
    # This epoch lives in protected host configuration, outside the SQLite
    # data volume. Restoring a data backup does not authorize an older image.
    marker = CONFIG / BUDGET_CONTRACT_MARKER
    if not os.path.lexists(marker):
        return False
    if not protected(marker).is_file() or marker.read_text() != "1\n":
        raise RuntimeError("Invalid spending writer activation marker.")
    return True


def asset_history_activated():
    # This host epoch covers the corrected reader and continuity policy as well
    # as the persisted guard. A data-only restore must not permit an old image.
    marker = CONFIG / ASSET_HISTORY_MARKER
    if not os.path.lexists(marker):
        return False
    if not protected(marker).is_file() or marker.read_text() != "1\n":
        raise RuntimeError("Invalid asset-history activation marker; compatible forward repair is required.")
    return True


def paid_activation_required():
    marker = CONFIG / PAID_ACTIVATION_MARKER
    if not os.path.lexists(marker):
        return False
    if not protected(marker).is_file() or marker.read_text() != "1\n":
        raise RuntimeError("Invalid paid-feature activation hold; operator review is required.")
    return True


def write_override(path, image, runtime):
    if not image_allowed(image):
        raise RuntimeError("Unexpected image namespace.")
    settings = dict(runtime, CUTLINE_ADMISSION_LOCK=GATE_TARGET, CUTLINE_REQUIRE_EXISTING_DATA="1")
    mount = {"type": "bind", "source": str(CONFIG / "admission.lock"),
             "target": GATE_TARGET, "read_only": True, "bind": {"create_host_path": False}}
    write_production_file(path, json.dumps({"services": {"studio": {
        "image": image, "environment": settings, "volumes": [mount],
    }}}))


def compose(override, *args):
    return (DOCKER, "compose", "--project-name", "cutline-studio",
            "--env-file", str(protected(BASE / ".env")),
            "-f", str(protected(CONFIG / "compose.yaml")),
            "-f", str(protected(CONFIG / "private-edge.yaml")), "-f", str(override), *args)


def assert_gate_mounted():
    mounts = json.loads(output(DOCKER, "inspect", "--format", "{{json .Mounts}}", CONTAINER))
    matching = [m for m in mounts if m.get("Destination") == GATE_TARGET]
    if len(matching) != 1:
        raise RuntimeError("Current container lacks the admission fence; perform a controlled bootstrap.")
    m = matching[0]
    if (m.get("Type"), m.get("Source"), m.get("RW")) != ("bind", str(CONFIG / "admission.lock"), False):
        raise RuntimeError("Current container admission mount is not the protected read-only file.")
    configured = output(DOCKER, "inspect", "--format",
                        '{{range .Config.Env}}{{if eq . "CUTLINE_ADMISSION_LOCK=/run/cutline-admission.lock"}}yes{{end}}{{end}}',
                        CONTAINER)
    if configured != "yes":
        raise RuntimeError("Current container did not enable the admission fence.")


def image_label(image, label):
    return output(DOCKER, "image", "inspect", "--format",
                  '{{index .Config.Labels "' + label + '"}}', image)


def assert_gate_image(image):
    if image_label(image, GATE_LABEL) != "1":
        raise RuntimeError("The image does not implement the admission fence.")


def assert_paid_off():
    for flag, value in PAID_OFF.items():
        # Only report an exact fixed non-secret match, never enumerate the
        # container environment or print provider credential values.
        pattern = ('{{range .Config.Env}}{{if eq . "' + flag + '=' + value +
                   '"}}yes{{end}}{{end}}')
        if output(DOCKER, "inspect", "--format", pattern, CONTAINER) != "yes":
            raise RuntimeError("The fallback image did not disable paid features.")


@contextmanager
def exclusive_admission(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        entry = os.fstat(fd)
        if not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.geteuid() or entry.st_mode & 0o022:
            raise RuntimeError("The admission lock is not a protected root-owned file.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("The worker or a Short request is active; retry after it settles.") from error
        yield
    finally:
        os.close(fd)


def _states(db, table, column, known):
    values = {row[0] for row in db.execute(f"SELECT DISTINCT {column} FROM {table}")}
    if not values <= set(known):
        raise RuntimeError("Unknown saved work state; compatible forward repair is required.")
    return values


def _assert_review_history(db):
    # Reviewed cutline.review-service.v1 tables and all immutability guards.
    # Compare inert SQLite metadata; never import or execute application code.
    objects = sorted((name, kind, " ".join((sql or "").strip().rstrip(";").split()))
                     for name, kind, sql in db.execute(
                         "SELECT name,type,sql FROM sqlite_master WHERE name GLOB 'v3_review_*'"))
    fingerprint = hashlib.sha256(json.dumps(objects, separators=(",", ":")).encode()).hexdigest()
    if fingerprint != REVIEW_SCHEMA_FINGERPRINT:
        raise RuntimeError("Unknown or incomplete V3 review contract; restore compatible history before rollout.")
    scopes = list(db.execute("SELECT account_id,workspace_id FROM v3_workspace WHERE singleton=1"))
    if len(scopes) != 1:
        raise RuntimeError("The V3 review workspace identity is unavailable.")
    scope = json.dumps({"account_id": scopes[0][0], "workspace_id": scopes[0][1]},
                       sort_keys=True, separators=(",", ":"))
    metadata = list(db.execute("SELECT singleton,version,contract,scope FROM v3_review_schema"))
    if metadata != [(1, 1, "cutline.review-service.v1", scope)]:
        raise RuntimeError("The saved V3 review version or workspace is unsupported.")
    if (db.execute("SELECT 1 FROM v3_review_sessions s LEFT JOIN v3_runs r ON r.id=s.run_id "
                   "WHERE r.id IS NULL LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM v3_review_evidence e LEFT JOIN v3_review_sessions s ON s.id=e.session_id "
                          "WHERE s.id IS NULL LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM v3_review_decisions d LEFT JOIN v3_review_sessions s ON s.id=d.session_id "
                          "WHERE s.id IS NULL LIMIT 1").fetchone()):
        raise RuntimeError("The saved V3 review history has missing owners; restore compatible evidence.")


def _assert_asset_history(db):
    # The host pins the reviewed table, explicit/automatic indexes and three
    # guards. Inspect only inert metadata, including unexpected objects attached
    # to the table or using the asset prefix; never import application DDL.
    objects = sorted((name, kind, table,
                      " ".join(sql.replace("IF NOT EXISTS ", "").strip().rstrip(";").split()) if sql else None)
                     for name, kind, table, sql in db.execute(
                         "SELECT name,type,tbl_name,sql FROM sqlite_master "
                         "WHERE tbl_name='v3_assets' OR name GLOB 'v3_asset*'"))
    fingerprint = hashlib.sha256(json.dumps(objects, separators=(",", ":")).encode()).hexdigest()
    if fingerprint != ASSET_HISTORY_FINGERPRINT:
        raise RuntimeError("Unknown or incomplete V3 asset-history contract; a reviewed offline upgrade or forward repair is required.")


def _assert_director_history(db):
    # Pin this additive offline-only family, including every automatic index
    # and any attached object regardless of its name. The literal fingerprint
    # is reviewed host policy, never obtained by importing application code.
    objects = sorted((name, kind, table, " ".join(sql.strip().rstrip(";").split()) if sql else None)
                     for name, kind, table, sql in db.execute(
                         "SELECT name,type,tbl_name,sql FROM sqlite_master "
                         "WHERE name GLOB 'v3_director_*' OR tbl_name GLOB 'v3_director_*'"))
    fingerprint = hashlib.sha256(json.dumps(objects, separators=(",", ":")).encode()).hexdigest()
    if fingerprint != DIRECTOR_SCHEMA_FINGERPRINT:
        raise RuntimeError("Unknown or incomplete V3 director contract; restore compatible history before rollout.")
    scopes = list(db.execute("SELECT account_id,workspace_id FROM v3_workspace WHERE singleton=1"))
    if (len(scopes) != 1 or any(not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", value)
                                for value in scopes[0])):
        raise RuntimeError("The V3 director workspace identity is unavailable.")
    scope = json.dumps({"account_id": scopes[0][0], "workspace_id": scopes[0][1]},
                       sort_keys=True, separators=(",", ":"))
    metadata = list(db.execute("SELECT singleton,version,contract,scope FROM v3_director_schema"))
    if metadata != [(1, 1, "cutline.director-journal.v1", scope)]:
        raise RuntimeError("The saved V3 director version or workspace is unsupported.")
    parents = (
        ("v3_director_contexts", "parent_id", "v3_director_contexts", "id"),
        ("v3_director_jobs", "context_id", "v3_director_contexts", "id"),
        ("v3_director_intents", "job_id", "v3_director_jobs", "id"),
        ("v3_director_responses", "attempt_id", "v3_director_intents", "id"),
        ("v3_director_assessments", "attempt_id", "v3_director_intents", "id"),
        ("v3_director_assessments", "attempt_id", "v3_director_responses", "attempt_id"),
        ("v3_director_results", "job_id", "v3_director_jobs", "id"),
    )
    for table, column, parent, key in parents:
        # Only the root source context may omit its parent. All identifiers in
        # this SQL are the fixed reviewed constants above, never request data.
        nullable = "c.parent_id IS NOT NULL AND " if column == "parent_id" else ""
        if db.execute(f"SELECT 1 FROM {table} c LEFT JOIN {parent} p ON p.{key}=c.{column} "
                      f"WHERE {nullable}p.{key} IS NULL LIMIT 1").fetchone():
            raise RuntimeError("The saved V3 director history has missing owners; restore compatible evidence.")
    if db.execute("SELECT 1 FROM v3_director_intents GROUP BY job_id "
                  "HAVING min(ordinal)!=1 OR max(ordinal)!=count(*) LIMIT 1").fetchone():
        raise RuntimeError("The saved V3 director attempt order is incomplete.")
    if db.execute("SELECT 1 FROM v3_director_intents i "
                  "LEFT JOIN v3_director_responses r ON r.attempt_id=i.id "
                  "LEFT JOIN v3_director_assessments a ON a.attempt_id=i.id "
                  "WHERE (r.attempt_id IS NULL OR a.attempt_id IS NULL) AND ("
                  "EXISTS(SELECT 1 FROM v3_director_results t WHERE t.job_id=i.job_id) OR "
                  "EXISTS(SELECT 1 FROM v3_director_intents n WHERE n.job_id=i.job_id AND n.ordinal>i.ordinal)) "
                  "LIMIT 1").fetchone():
        raise RuntimeError("The saved V3 director result or correction is missing earlier evidence.")
    # A final local intent may remain uncertain after interruption. This family
    # has no background consumer or spending authority; do not turn it into a
    # provider queue or retry it. The service revalidates content on access.


def _assert_timing_history(db):
    # These proposals are inert local edit history, not a provider queue. Pin
    # every persisted object, including automatic indexes and unprefixed
    # attachments. Inspect metadata only; never import the timing service.
    objects = sorted((name, kind, table, " ".join(sql.strip().rstrip(";").split()) if sql else None)
                     for name, kind, table, sql in db.execute(
                         "SELECT name,type,tbl_name,sql FROM sqlite_master "
                         "WHERE lower(name) GLOB 'v3_timing_*' OR lower(tbl_name) GLOB 'v3_timing_*'"))
    fingerprint = hashlib.sha256(json.dumps(objects, separators=(",", ":")).encode()).hexdigest()
    if fingerprint != TIMING_SCHEMA_FINGERPRINT:
        raise RuntimeError("Unknown or incomplete V3 timing contract; restore compatible history before rollout.")
    scopes = list(db.execute("SELECT account_id,workspace_id FROM v3_workspace WHERE singleton=1"))
    if (len(scopes) != 1 or any(not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", value)
                                for value in scopes[0])):
        raise RuntimeError("The V3 timing workspace identity is unavailable.")
    scope = json.dumps({"account_id": scopes[0][0], "workspace_id": scopes[0][1]},
                       sort_keys=True, separators=(",", ":"))
    metadata = list(db.execute("SELECT singleton,version,contract,scope FROM v3_timing_schema"))
    if metadata != [(1, 1, "cutline.timing-revision.v1", scope)]:
        raise RuntimeError("The saved V3 timing version or workspace is unsupported.")
    if db.execute("SELECT 1 FROM v3_timing_plans p "
                  "LEFT JOIN v3_runs r ON r.id=p.parent_run_id "
                  "LEFT JOIN v3_execution_revisions e ON e.id=r.revision_id "
                  "WHERE r.id IS NULL OR e.id IS NULL LIMIT 1").fetchone():
        raise RuntimeError("The saved V3 timing history has missing owners; restore compatible evidence.")
    # Current eligibility, original-source bytes, policy and document hashes
    # remain service checks. Rejected/stale proposals stay history. An admitted
    # edit is a normal V3 run and is still subject to every queue/receipt hold.


def _assert_database_idle(db, directory, *, require_contract):
    # The helper never imports application code. Only the explicitly reviewed
    # schema versions below may participate in an unattended image switch.
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    spend = {"v3_spend_reservations", "v3_spend_events", "v3_spend_evidence", "v3_spend_holds"}
    graph = {"v3_workspace", "v3_runs", "v3_nodes", "v3_attempts", "v3_assets", "v3_events", "v3_execution_revisions"}
    provider = {"v3_provider_attempts", "v3_provider_events"}
    review = {"v3_review_schema", "v3_review_sessions", "v3_review_evidence", "v3_review_decisions"}
    director = {"v3_director_schema", "v3_director_contexts", "v3_director_jobs", "v3_director_intents",
                "v3_director_responses", "v3_director_assessments", "v3_director_results"}
    timing = {"v3_timing_schema", "v3_timing_plans"}
    has_review_objects = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name GLOB 'v3_review_*' LIMIT 1").fetchone() is not None
    has_asset_objects = db.execute(
        "SELECT 1 FROM sqlite_master WHERE tbl_name='v3_assets' OR name GLOB 'v3_asset*' LIMIT 1").fetchone() is not None
    has_director_objects = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name GLOB 'v3_director_*' OR tbl_name GLOB 'v3_director_*' LIMIT 1").fetchone() is not None
    has_timing_objects = db.execute(
        "SELECT 1 FROM sqlite_master WHERE lower(name) GLOB 'v3_timing_*' OR lower(tbl_name) GLOB 'v3_timing_*' LIMIT 1").fetchone() is not None
    known = spend | graph | provider | review | director | timing | {"v3_api_plans"}
    if {name for name in tables if name.startswith("v3_")} - known:
        raise RuntimeError("Unknown V3 schema; compatible forward repair is required.")
    for group in (spend, graph, provider, review, director, timing):
        if tables & group and not group <= tables:
            raise RuntimeError("Incomplete V3 schema; restore compatible evidence before rollout.")
    if has_review_objects and not review <= tables:
        raise RuntimeError("Incomplete V3 review schema; restore compatible evidence before rollout.")
    if has_asset_objects and not graph <= tables:
        raise RuntimeError("Incomplete V3 asset-history schema; restore compatible evidence before rollout.")
    if has_director_objects and not director <= tables:
        raise RuntimeError("Incomplete V3 director schema; restore compatible evidence before rollout.")
    if has_timing_objects and not timing <= tables:
        raise RuntimeError("Incomplete V3 timing schema; restore compatible evidence before rollout.")
    if tables & (graph | provider | review | director | timing | {"v3_api_plans"}) and not spend <= tables:
        raise RuntimeError("The V3 spending history is incomplete.")
    if tables & (provider | review | director | timing | {"v3_api_plans"}) and not graph <= tables:
        raise RuntimeError("The V3 execution history is incomplete.")
    marker = directory / BUDGET_CONTRACT_MARKER
    marked = os.path.lexists(marker)
    if require_contract or marked or "cutline_budget_contract" in tables:
        if ("cutline_budget_contract" not in tables or not marked or marker.is_symlink()
                or not marker.is_file() or marker.read_bytes() != b"1\n"
                or list(db.execute("SELECT singleton,version FROM cutline_budget_contract")) != [(1, 1)]):
            raise RuntimeError("The saved spending writer contract is unavailable or unsupported.")
    if not {"runs", "steps"} <= tables:
        raise RuntimeError("The saved legacy queue is incomplete.")
    if _states(db, "runs", "state", {"queued", "running", "hold", "review", "approved"}) & {"queued", "running"}:
        raise RuntimeError("A Short is queued or running; retry after it settles.")
    if _states(db, "steps", "state", {"ready", "dispatching", "accepted", "done", "uncertain", "retryable", "rejected"}) & {"dispatching", "accepted", "uncertain"}:
        raise RuntimeError("A saved provider operation or unknown purchase is unresolved; replacement is held.")
    if spend <= tables:
        states = _states(db, "v3_spend_reservations", "state",
            {"prepared", "dispatching", "accepted", "uncertain", "settled", "released", "corrected"})
        if states & {"dispatching", "accepted", "uncertain"}:
            raise RuntimeError("A V3 provider receipt or unknown purchase is unresolved; replacement is held.")
    if graph <= tables:
        _assert_asset_history(db)
        versions = list(db.execute("SELECT singleton,schema_version FROM v3_workspace"))
        if versions != [(1, 1)]:
            raise RuntimeError("Unknown V3 execution version; compatible forward repair is required.")
        if _states(db, "v3_runs", "state", {"queued", "running", "hold", "review", "cancelled"}) & {"queued", "running"}:
            raise RuntimeError("A V3 run is queued or running; retry after it settles.")
        nodes = _states(db, "v3_nodes", "state", {"pending", "running", "dispatching", "accepted", "uncertain", "done", "failed", "cancelled"})
        attempts = _states(db, "v3_attempts", "state", {"running", "dispatching", "accepted", "uncertain", "completed", "failed", "interrupted"})
        if (nodes | attempts) & {"running", "dispatching", "accepted", "uncertain"}:
            raise RuntimeError("A V3 operation or receipt remains unresolved; replacement is held.")
        if db.execute("SELECT 1 FROM v3_attempts WHERE receipt IS NOT NULL AND state!='completed' LIMIT 1").fetchone():
            raise RuntimeError("A retained V3 receipt needs reconciliation before replacement.")
    if provider <= tables:
        phases = _states(db, "v3_provider_attempts", "phase", {"prepared", "dispatching", "accepted", "completed", "failed", "cancelled", "uncertain", "hold", "downloaded", "rejected"})
        if phases - {"prepared", "downloaded", "rejected"}:
            raise RuntimeError("A retained V3 provider operation needs reconciliation before replacement.")
    if has_review_objects:
        _assert_review_history(db)
    if has_director_objects:
        _assert_director_history(db)
    if has_timing_objects:
        _assert_timing_history(db)


def assert_idle(mount, *, require_contract=False):
    if not (mount / "studio.sqlite3").is_file():
        raise RuntimeError("Production database not found; refusing replacement.")
    for file in mount.rglob("studio.sqlite3"):
        if file.is_symlink():
            raise RuntimeError("A saved workspace database is not a regular local authority.")
        with sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=4) as db:
            db.execute("BEGIN")
            _assert_database_idle(db, file.parent, require_contract=require_contract)


class StopRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def probe(route):
    try:
        with build_opener(StopRedirect).open(ORIGIN + route, timeout=4) as response:
            return response.status
    except HTTPError as error:
        return error.code


def verify(runtime):
    for _ in range(36):
        try:
            if probe("/healthz") == 200:
                break
        except (URLError, ConnectionError, TimeoutError):
            pass
        time.sleep(1)
    else:
        raise RuntimeError("Worker/web health check failed.")
    if probe("/sign-in") != 200 or probe("/api/runs") != 401:
        raise RuntimeError("Sign-in or anonymous data boundary failed.")
    if runtime["CUTLINE_PUBLIC_SIGNUP"] == "1" and probe("/sign-up") != 200:
        raise RuntimeError("Enabled public sign-up is unavailable.")


def switch(image, previous, runtime, *, prior_budget_compatible, budget_activated,
           prior_contract_compatible, contract_activated, prior_asset_compatible, asset_activated):
    """Switch under the exclusive admission lock, with no active or queued work."""
    money_compatible = prior_budget_compatible and prior_contract_compatible
    compatible = money_compatible and prior_asset_compatible
    if contract_activated and not money_compatible:
        raise RuntimeError("An incompatible predecessor cannot reopen an activated data volume; forward repair is required.")
    if contract_activated and not budget_activated:
        raise RuntimeError("The protected spending activation history is incomplete.")
    if asset_activated and (not compatible or not contract_activated):
        raise RuntimeError("The protected asset-history epoch requires compatible images and spending history; forward repair is required.")
    safe_runtime = dict(runtime, **PAID_OFF)
    retained_activation_hold = paid_activation_required()
    activation_held = not compatible or not asset_activated or retained_activation_hold
    effective_runtime = safe_runtime if activation_held else runtime
    current = CONFIG / "current.image.json"
    with tempfile.TemporaryDirectory(prefix="cutline-rollout-", dir=CONFIG) as temp:
        incoming, rollback = Path(temp) / "incoming.json", Path(temp) / "rollback.json"
        write_override(incoming, image, effective_runtime)
        # Older readers may lack the reference ancestry and bounded-file checks
        # even when they preserve the asset trigger and spending contract.
        write_override(rollback, previous if compatible else image, effective_runtime)
        invoke(*compose(incoming, "config", "--quiet"))
        invoke(*compose(rollback, "config", "--quiet"))
        try:
            if not compatible or not asset_activated:
                # Persist only the capable image before stopping the legacy
                # container. SIGKILL cannot leave a durable old-image fallback.
                write_override(current, image, safe_runtime)
                write_production_file(CONFIG / PAID_ACTIVATION_MARKER, "1\n")
                invoke(*compose(rollback, "stop", "studio"))
            if not budget_activated:
                write_production_file(CONFIG / ACCOUNT_BUDGET_MARKER, "1\n")
            if not contract_activated:
                write_production_file(CONFIG / BUDGET_CONTRACT_MARKER, "1\n")
            if not asset_activated:
                write_production_file(CONFIG / ASSET_HISTORY_MARKER, "1\n")
            invoke(*compose(incoming, "up", "-d", "--no-build", "--pull", "never", "--no-deps", "studio"))
            assert_gate_mounted()
            if activation_held:
                assert_paid_off()
            verify(effective_runtime)
            write_override(current, image, effective_runtime)
            if activation_held:
                print("The compatible image is ready with paid features held. Separate operator-reviewed activation is required.")
        except (RuntimeError, OSError, subprocess.SubprocessError):
            if not compatible:
                write_override(current, image, safe_runtime)
                invoke(*compose(rollback, "stop", "studio"))
                print("Readiness failed; the capable image is stopped with paid features disabled. "
                      "Do not reopen this volume with the old image; compatible forward repair is required.", file=sys.stderr)
                raise
            write_override(current, previous, effective_runtime)
            try:
                invoke(*compose(rollback, "up", "-d", "--no-build", "--pull", "never", "--no-deps", "studio"))
                assert_gate_mounted()
                if activation_held:
                    assert_paid_off()
                verify(effective_runtime)
            except (RuntimeError, OSError, subprocess.SubprocessError):
                invoke(*compose(rollback, "stop", "studio"))
                raise
            print("Readiness failed; restored the previous spending-and-asset-compatible Cutline image.", file=sys.stderr)
            raise


def deploy(sha, digest, username, token):
    if os.geteuid() != 0:
        raise RuntimeError("Run only as the installed root-owned deployment helper.")
    protected(BASE)
    protected(CONFIG)
    runtime = runtime_config()
    image = REGISTRY + "@" + digest
    with (CONFIG / "release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = output(DOCKER, "inspect", "--format", "{{.Config.Image}}", CONTAINER)
        if not image_allowed(previous):
            raise RuntimeError("Current image is outside Cutline’s release namespace.")
        running_id = output(DOCKER, "inspect", "--format", "{{.Image}}", CONTAINER)
        fallback_id = output(DOCKER, "image", "inspect", "--format", "{{.Id}}", previous)
        if not running_id or running_id != fallback_id:
            raise RuntimeError("The previous release reference no longer resolves to the running image.")
        assert_gate_image(previous)
        prior_budget_compatible = image_label(previous, ACCOUNT_BUDGET_LABEL) == "1"
        prior_contract_compatible = image_label(previous, BUDGET_CONTRACT_LABEL) == "1"
        prior_asset_compatible = image_label(previous, ASSET_HISTORY_LABEL) == "1"
        budget_activated = account_budget_activated()
        contract_activated = budget_contract_activated()
        asset_activated = asset_history_activated()
        retained_activation_hold = paid_activation_required()
        assert_gate_mounted()
        if contract_activated and (not prior_budget_compatible or not prior_contract_compatible or not budget_activated):
            raise RuntimeError("The activated spending contract requires a compatible image and host history; forward repair is required.")
        if asset_activated and (not prior_asset_compatible or not contract_activated or not budget_activated):
            raise RuntimeError("The activated asset-history contract requires a compatible image and host history; forward repair is required.")
        if not prior_budget_compatible or not prior_contract_compatible or not prior_asset_compatible or not asset_activated:
            # Older releases did not fence paid topic suggestions. First
            # activation requires a controlled ingress pause/drain and a
            # legacy restart with all paid features already disabled.
            assert_paid_off()
        if image == previous:
            if not prior_budget_compatible or not prior_contract_compatible:
                raise RuntimeError("The current image does not enforce the spending writer contract.")
            if not prior_asset_compatible:
                raise RuntimeError("The current image does not enforce the asset-history reader contract.")
            revision = output(DOCKER, "image", "inspect", "--format",
                              '{{index .Config.Labels "org.opencontainers.image.revision"}}', image)
            if revision != sha:
                raise RuntimeError("The current image revision does not match the verified commit.")
            # A same-image retry is not evidence that the data volume or saved
            # history still matches. Every retry uses the same read-only gate.
            mount = Path(output(DOCKER, "volume", "inspect", "--format", "{{.Mountpoint}}", VOLUME))
            with exclusive_admission(CONFIG / "admission.lock"):
                assert_idle(mount, require_contract=True)
                if not asset_activated:
                    write_override(CONFIG / "current.image.json", image, dict(runtime, **PAID_OFF))
                    write_production_file(CONFIG / PAID_ACTIVATION_MARKER, "1\n")
                if not budget_activated:
                    write_production_file(CONFIG / ACCOUNT_BUDGET_MARKER, "1\n")
                if not contract_activated:
                    write_production_file(CONFIG / BUDGET_CONTRACT_MARKER, "1\n")
                if not asset_activated:
                    write_production_file(CONFIG / ASSET_HISTORY_MARKER, "1\n")
            if retained_activation_hold or not asset_activated:
                assert_paid_off()
                verify(dict(runtime, **PAID_OFF))
                print("Cutline is already at the requested immutable image with paid features held; separate activation is required.")
            else:
                verify(runtime)
                print("Cutline is already at the requested immutable image.")
            return
        with tempfile.TemporaryDirectory(prefix="cutline-ghcr-") as auth:
            invoke(DOCKER, "--config", auth, "login", "ghcr.io", "--username", username,
                   "--password-stdin", input=token + "\n", text=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            invoke(DOCKER, "--config", auth, "pull", "--platform", "linux/arm64", image, timeout=240)
        revision = output(DOCKER, "image", "inspect", "--format",
                          '{{index .Config.Labels "org.opencontainers.image.revision"}}', image)
        if revision != sha:
            raise RuntimeError("The image revision does not match the verified commit.")
        mount = Path(output(DOCKER, "volume", "inspect", "--format", "{{.Mountpoint}}", VOLUME))
        assert_gate_image(image)
        if image_label(image, ACCOUNT_BUDGET_LABEL) != "1":
            raise RuntimeError("The image does not enforce account-wide budgets; refusing downgrade.")
        if image_label(image, BUDGET_CONTRACT_LABEL) != "1":
            raise RuntimeError("The image does not enforce the spending writer contract; refusing downgrade.")
        if image_label(image, ASSET_HISTORY_LABEL) != "1":
            raise RuntimeError("The image does not enforce the asset-history reader contract; refusing downgrade.")
        with exclusive_admission(CONFIG / "admission.lock"):
            assert_idle(mount, require_contract=contract_activated)
            switch(image, previous, runtime, prior_budget_compatible=prior_budget_compatible,
                   budget_activated=budget_activated, prior_contract_compatible=prior_contract_compatible,
                   contract_activated=contract_activated, prior_asset_compatible=prior_asset_compatible,
                   asset_activated=asset_activated)
        print("Cutline deployed: " + sha)


def main():
    if len(sys.argv) != 5 or sys.argv[1] != ASSET_HISTORY_PROTOCOL:
        raise RuntimeError("Expected asset-history-v1 protocol, commit SHA, registry digest and registry user.")
    _, _, sha, digest, user = sys.argv
    if not SHA.fullmatch(sha) or not DIGEST.fullmatch(digest) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\[\]-]{0,79}", user):
        raise RuntimeError("Invalid commit, digest or registry username.")
    token = sys.stdin.readline(2049).rstrip("\n")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{32,2048}", token):
        raise RuntimeError("Missing short-lived registry token.")
    os.umask(0o077)
    deploy(sha, digest, user, token)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
        print("Cutline deploy failed: " + str(error), file=sys.stderr)
        sys.exit(1)


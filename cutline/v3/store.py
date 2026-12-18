"""Durable V3 graph state in a separate namespace of a workspace database."""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from threading import get_ident
from dataclasses import dataclass
from os import getpid
import json
import re
import time
import uuid

from ..db import Conflict
from .execution import EXECUTION_SCHEMA, ExecutionRevision, TrustedScope, canonical, digest_json
from .private_claimed_revision import CLAIMED_EXPORT_COMPILER, PrivateClaimedRevision
from .private_narrated_revision import NARRATED_EXPORT_COMPILER, PrivateNarratedRevision
from .private_narrated_dissolve_revision import NARRATED_DISSOLVE_COMPILER, PrivateNarratedDissolveRevision
from .private_dissolve_revision import DISSOLVE_COMPILER, PrivateDissolveRevision
from .private_gain_execution_revision import (GAIN_EXEC_COMPILER, NORMALIZATION_COMPILER,
    PrivateGainExecutionRevision, PrivateNormalizationRevision)
from .private_gain_revision import (GAIN_COMPILER, GAIN_PARK_EVENT, GAIN_PARK_REASON, PrivateGainRevision,
                                    is_parked_gain_admission)
from .private_gain_vault import existing_private_gain_assets, require_separate_gain_vault
from .speech_execution import LONG_SILENT_COMPILER, SUPPORTED_COMPILERS, read_supported_revision
from .speech import SPEECH_COMPILERS, matches_raw_speech
from . import asset_history


class UnsupportedSavedRevision(Conflict):
    """An identity-verified, in-scope archive names a reader we don't support."""


def _unique_archive_keys(pairs):
    document = dict(pairs)
    if len(document) != len(pairs):
        raise ValueError("Ambiguous saved execution envelope.")
    return document


_SUBMISSION = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_RECEIPT = re.compile(r"[A-Za-z0-9_-]{1,200}\Z")
_EXPIRED_PLAN = "The plan quote expired with unsent reservations."
MAX_LOCAL_ATTEMPTS = 3
_PRIVATE_NATIVE_READERS = {
    CLAIMED_EXPORT_COMPILER: PrivateClaimedRevision,
    NARRATED_EXPORT_COMPILER: PrivateNarratedRevision,
    DISSOLVE_COMPILER: PrivateDissolveRevision,
    GAIN_COMPILER: PrivateGainRevision,
    GAIN_EXEC_COMPILER: PrivateGainExecutionRevision,
    NORMALIZATION_COMPILER: PrivateNormalizationRevision,
    NARRATED_DISSOLVE_COMPILER: PrivateNarratedDissolveRevision,
}
_PRIVATE_GAIN_WRITERS = (GAIN_EXEC_COMPILER, NORMALIZATION_COMPILER)
_PRIVATE_DEDICATED_TICK = (*_PRIVATE_GAIN_WRITERS, NARRATED_DISSOLVE_COMPILER)
_PRIVATE_PHYSICAL_VAULT = (GAIN_COMPILER, *_PRIVATE_DEDICATED_TICK)
# An acquired poll counts even if the process dies before the callback returns.
# Only synthetic adapters use this policy. It authorizes no live reads.
POLL_DELAYS = (0, 1, 2, 4, 8, 16, 30, 30)
_DDL = (
    """CREATE TABLE IF NOT EXISTS v3_workspace (
       singleton INTEGER PRIMARY KEY CHECK(singleton=1), account_id TEXT NOT NULL,
       workspace_id TEXT NOT NULL, schema_version INTEGER NOT NULL CHECK(schema_version=1))""",
    """CREATE TABLE IF NOT EXISTS v3_execution_revisions (
       id TEXT PRIMARY KEY, digest TEXT NOT NULL, document TEXT NOT NULL,
       created INTEGER NOT NULL DEFAULT(unixepoch()))""",
    """CREATE TABLE IF NOT EXISTS v3_runs (
       id TEXT PRIMARY KEY, revision_id TEXT NOT NULL REFERENCES v3_execution_revisions(id),
       request_id TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL,
       state TEXT NOT NULL CHECK(state IN ('queued','running','hold','review','cancelled')),
       cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0,1)),
       public_error TEXT, created INTEGER NOT NULL DEFAULT(unixepoch()),
       updated INTEGER NOT NULL DEFAULT(unixepoch()))""",
    """CREATE TABLE IF NOT EXISTS v3_nodes (
       run_id TEXT NOT NULL REFERENCES v3_runs(id), node_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
       kind TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN
       ('pending','running','dispatching','accepted','uncertain','done','failed','cancelled')),
       request_digest TEXT NOT NULL, dependencies TEXT NOT NULL,
       claim_token TEXT, generation INTEGER NOT NULL DEFAULT 0, asset_revision_id TEXT,
       reason TEXT, PRIMARY KEY(run_id,node_id))""",
    """CREATE TABLE IF NOT EXISTS v3_attempts (
       id TEXT PRIMARY KEY, run_id TEXT NOT NULL, node_id TEXT NOT NULL, revision_id TEXT NOT NULL,
       claim_token TEXT NOT NULL, request_digest TEXT NOT NULL, request_json TEXT NOT NULL,
       transport TEXT NOT NULL DEFAULT 'local' CHECK(transport IN ('local','synthetic_offline')),
       state TEXT NOT NULL, receipt TEXT, asset_revision_id TEXT,
       created INTEGER NOT NULL DEFAULT(unixepoch()), updated INTEGER NOT NULL DEFAULT(unixepoch()),
       FOREIGN KEY(run_id,node_id) REFERENCES v3_nodes(run_id,node_id))""",
    """CREATE TABLE IF NOT EXISTS v3_assets (
       revision_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL, kind TEXT NOT NULL,
       sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
       relative_path TEXT NOT NULL UNIQUE, metadata_json TEXT NOT NULL, provenance TEXT NOT NULL,
       producer_node_id TEXT, producer_attempt_id TEXT REFERENCES v3_attempts(id),
       created INTEGER NOT NULL DEFAULT(unixepoch()))""",
    "CREATE UNIQUE INDEX IF NOT EXISTS v3_asset_attempt ON v3_assets(producer_attempt_id) WHERE producer_attempt_id IS NOT NULL",
    """CREATE TABLE IF NOT EXISTS v3_events (
       id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES v3_runs(id), node_id TEXT,
       kind TEXT NOT NULL, detail TEXT NOT NULL, created INTEGER NOT NULL DEFAULT(unixepoch()))""",
    "CREATE INDEX IF NOT EXISTS v3_queue ON v3_runs(state,created)",
    "CREATE INDEX IF NOT EXISTS v3_attempt_node ON v3_attempts(run_id,node_id,created)",
)
_GRAPH_GUARDS = tuple(
    f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table} "
    "BEGIN SELECT RAISE(ABORT,'V3 historical evidence is immutable'); END"
    for table in ("v3_execution_revisions", "v3_assets", "v3_events", "v3_workspace")
    for action in ("UPDATE", "DELETE")
) + (
    "CREATE TRIGGER IF NOT EXISTS v3_attempt_identity_immutable BEFORE UPDATE OF "
    "id,run_id,node_id,revision_id,request_digest,request_json,created ON v3_attempts "
    "BEGIN SELECT RAISE(ABORT,'V3 attempt identity is immutable'); END",
    "CREATE TRIGGER IF NOT EXISTS v3_attempt_receipt_immutable BEFORE UPDATE OF receipt ON v3_attempts "
    "WHEN OLD.receipt IS NOT NULL AND NEW.receipt IS NOT OLD.receipt "
    "BEGIN SELECT RAISE(ABORT,'V3 receipt identity is immutable'); END",
    "CREATE TRIGGER IF NOT EXISTS v3_run_identity_immutable BEFORE UPDATE OF "
    "id,revision_id,request_id,request_digest,created ON v3_runs "
    "BEGIN SELECT RAISE(ABORT,'V3 run identity is immutable'); END",
)


@dataclass(frozen=True)
class Claim:
    run_id: str
    revision_id: str
    node_id: str
    attempt_id: str
    token: str
    request_digest: str
    node_digest: str
    state: str
    receipt: str | None = None


class V3Store:
    def __init__(self, legacy_store, scope: TrustedScope, *, fixture_plan_digest=None, fixture_receipt=None,
                 fixture_poll_ready=None, initialize=True, long_silent_worker=False, private_claimed_worker=False,
                 private_narrated_worker=False, private_dissolve_worker=False, private_gain_admission=False,
                 private_gain_execution=False, private_narrated_dissolve_worker=False, private_normalization=False):
        if not isinstance(scope, TrustedScope):
            raise ValueError("A trusted workspace scope is required.")
        self.legacy, self.scope, self.root = legacy_store, scope, legacy_store.root
        self._shared_read_snapshot = ContextVar("v3_shared_read_snapshot", default=None)
        self._gain_write_owner = ContextVar("v3_gain_write_owner", default=None)
        self._gain_tick_owner = ContextVar("v3_gain_tick_owner", default=None)
        self._long_silent_worker = long_silent_worker is True and fixture_plan_digest is None
        self._long_silent_resume = False
        private_workers = (private_claimed_worker, private_narrated_worker, private_dissolve_worker,
                           private_gain_admission, private_gain_execution, private_narrated_dissolve_worker, private_normalization)
        if (any(type(flag) is not bool for flag in private_workers) or sum(private_workers) > 1
                or (any(private_workers) and
                    (scope != TrustedScope("owner", "default") or long_silent_worker is not False
                 or fixture_plan_digest is not None or fixture_receipt is not None or fixture_poll_ready is not None
                 or legacy_store.allow_legacy_key is not False or legacy_store.account_budget is not None))):
            raise Conflict("The private native worker requires a separate owner offline scope.")
        if private_gain_admission or private_gain_execution or private_narrated_dissolve_worker or private_normalization:
            from .private_gain_vault import require_gain_legacy_layout

            if initialize is not False:
                raise Conflict("Private gain requires an existing dedicated workspace; no bootstrap is permitted.")
            require_gain_legacy_layout(legacy_store)
        self._private_claimed_worker = private_claimed_worker
        self._private_compiler = (CLAIMED_EXPORT_COMPILER if private_claimed_worker else
                                  NARRATED_EXPORT_COMPILER if private_narrated_worker else
                                  DISSOLVE_COMPILER if private_dissolve_worker else
                                  GAIN_COMPILER if private_gain_admission else
                                  GAIN_EXEC_COMPILER if private_gain_execution else
                                  NORMALIZATION_COMPILER if private_normalization else
                                  NARRATED_DISSOLVE_COMPILER if private_narrated_dissolve_worker else None)
        self._fixture_plan_digest = fixture_plan_digest
        self._fixture_receipt = fixture_receipt
        if fixture_poll_ready is not None and (not fixture_plan_digest or not callable(fixture_receipt)
                                               or not callable(fixture_poll_ready)):
            raise ValueError("Only a bound fixture operation may add a receipt readiness check.")
        self._fixture_poll_ready = fixture_poll_ready
        budget = legacy_store.account_budget
        if scope.workspace_id != "default":
            if budget is None or self.root != budget.root / "owner-workspaces" / scope.workspace_id:
                raise Conflict("This execution workspace does not match the authenticated catalog.")
        elif budget is not None and self.root != budget.root:
            raise Conflict("This execution workspace does not match the authenticated catalog.")
        if private_narrated_dissolve_worker:
            self._narrated_dissolve_parents = (V3Store(legacy_store, scope, initialize=False, private_dissolve_worker=True),
                                              V3Store(legacy_store, scope, initialize=False, private_narrated_worker=True))
        # Existing graphs are checked before any constructor DDL. A missing or
        # altered asset guard is an explicit offline-upgrade hold, never a hint
        # to silently recreate immutable history protection.
        with self.legacy.tx(initialize) as cx:
            if private_gain_admission or private_gain_execution or private_narrated_dissolve_worker or private_normalization:
                require_separate_gain_vault(cx, self.root)
            existing_graph = asset_history.existing_graph(cx)
            if existing_graph:
                asset_history.validate(cx)
                asset_history.validate_constructor(cx, scope)
                return
            if not initialize:
                raise Conflict("The saved execution schema needs to be restored.")
            for statement in _DDL:
                cx.execute(statement)
            existing = cx.execute("SELECT account_id,workspace_id,schema_version FROM v3_workspace WHERE singleton=1").fetchone()
            if existing is not None and tuple(existing) != (scope.account_id, scope.workspace_id, 1):
                raise Conflict("This execution store belongs to a different workspace or version.")
            cx.execute("INSERT OR IGNORE INTO v3_workspace VALUES (1,?,?,1)", (scope.account_id, scope.workspace_id))
            for statement in _GRAPH_GUARDS:
                cx.execute(statement)
            asset_history.install_fresh(cx)

    def _owns_private_gain_tick(self, expected_compiler=GAIN_EXEC_COMPILER):
        return (expected_compiler in _PRIVATE_DEDICATED_TICK and self._private_compiler == expected_compiler
                and self._gain_tick_owner.get() == (getpid(), get_ident()))

    @contextmanager
    def _private_gain_tick(self, expected_compiler=GAIN_EXEC_COMPILER):
        """Bind a named dedicated adapter to one synchronous worker tick."""
        if (expected_compiler not in _PRIVATE_DEDICATED_TICK or self._private_compiler != expected_compiler
                or self._gain_tick_owner.get() is not None):
            raise Conflict("The dedicated private gain worker is unavailable.")
        token = self._gain_tick_owner.set((getpid(), get_ident()))
        try:
            yield
        finally:
            self._gain_tick_owner.reset(token)

    @contextmanager
    def _gain_file_write_guard(self):
        """One reentrant gain-only locker for this store/process/thread."""
        from .private_gain_vault import private_gain_admission_file_guard, require_gain_legacy_layout

        if self._private_compiler not in _PRIVATE_PHYSICAL_VAULT:
            raise Conflict("This workspace is not a private gain writer.")
        require_gain_legacy_layout(self.legacy)
        owner = (getpid(), get_ident())
        if self._gain_write_owner.get() == owner:
            yield
            return
        with private_gain_admission_file_guard(self.root):
            token = self._gain_write_owner.set(owner)
            try:
                yield
            finally:
                self._gain_write_owner.reset(token)

    @contextmanager
    def tx(self, write=True, *, share_reads=False, timeout=None):
        """Opt-in for a boundary that must read through the same SQLite snapshot.

        Nested service reads share that connection, not a later independent
        transaction. The outer service owns commit/rollback and lock order.
        Ordinary callers keep the existing isolated-transaction behavior.
        """
        shared = self._shared_read_snapshot.get()
        if shared is not None:
            connection, owner = shared
            if get_ident() != owner or write or share_reads or timeout is not None:
                raise Conflict("A nested operation cannot acquire a V3 writer.")
            yield connection
            return
        options = {} if timeout is None else {"timeout": timeout}
        # A latched private reader still loses access if this vault was
        # (unsupported) mounted as an app or its physical DB was replaced.
        gain_tx = self._private_compiler in _PRIVATE_PHYSICAL_VAULT
        guard = nullcontext()
        if gain_tx:
            from .private_gain_vault import require_gain_legacy_layout

            if write:
                guard = self._gain_file_write_guard()
            else:
                require_gain_legacy_layout(self.legacy)
        # Serialize both gain writers with the frozen app installer. Under
        # trusted Worker ingestion this joins the exact held file guard.
        with guard, self.legacy.tx(write, **options) as cx:
            if gain_tx:
                require_separate_gain_vault(cx, self.root)
            asset_history.validate(cx)
            token = self._shared_read_snapshot.set((cx, get_ident())) if share_reads else None
            try:
                yield cx
                if write:
                    asset_history.validate(cx)
            finally:
                if token is not None:
                    self._shared_read_snapshot.reset(token)

    @staticmethod
    def _event(cx, run_id, kind, detail, node_id=None):
        cx.execute("INSERT INTO v3_events(run_id,node_id,kind,detail) VALUES (?,?,?,?)",
                   (run_id, node_id, kind, detail))

    def create(self, revision: ExecutionRevision, *, request_id: str, precondition=None,
               on_new_run=None, verify_replay=None) -> str:
        """Admit through the existing immutable graph boundary.

        A trusted service may supply a database-only precondition, evaluated
        inside the final write transaction before any new run is inserted.
        It cannot be supplied by a public request. Identical admitted replays
        return their historical result without re-admitting cancelled parents.
        Optional trusted callbacks atomically persist or verify the source binding.
        """
        if not isinstance(revision, ExecutionRevision) or revision.scope != self.scope:
            raise Conflict("The execution revision belongs to another workspace.")
        revision.verify()
        if (not self._compiler_visible(revision.compiler_version)
                or (self._private_compiler is not None
                    and type(revision) is not _PRIVATE_NATIVE_READERS[self._private_compiler])):
            raise Conflict("This revision cannot be admitted by this offline worker.")
        if not isinstance(request_id, str) or not _SUBMISSION.fullmatch(request_id):
            raise ValueError("Use a bounded submission identifier.")
        gain_admission = revision.compiler_version == GAIN_COMPILER
        gain_execution = revision.compiler_version in _PRIVATE_GAIN_WRITERS
        narrated_dissolve = revision.compiler_version == NARRATED_DISSOLVE_COMPILER
        if narrated_dissolve:
            from .private_narrated_dissolve_revision import (_identities, compile_private_narrated_dissolve,
                                                              require_complete_parent_rows)

            if any(hook is not None for hook in (precondition, on_new_run, verify_replay)):
                raise Conflict("Private narrated dissolve does not accept admission callbacks.")
            if compile_private_narrated_dissolve(store=self, **_identities(revision)) != revision:
                raise Conflict("The proposed narrated dissolve does not match both exact completed parents.")
        elif gain_execution:
            from .private_gain_execution_revision import (compile_private_gain_render_revision,
                compile_private_normalization_revision, require_parked_gain_predecessor, require_parked_gain_bytes)

            if any(hook is not None for hook in (precondition, on_new_run, verify_replay)):
                raise Conflict("Private gain execution does not accept admission callbacks.")
            compile_child = (compile_private_gain_render_revision if revision.compiler_version == GAIN_EXEC_COMPILER
                             else compile_private_normalization_revision)
            actual = compile_child(revision.manifest["parked_run_id"], execution_store=self)
            if actual != revision:
                raise Conflict("The proposed gain execution does not match its exact parked predecessor.")
        elif gain_admission:
            from .private_gain_revision import _guard_gain_parent_rows, compile_private_gain_execution

            if any(hook is not None for hook in (precondition, on_new_run, verify_replay)):
                raise Conflict("The private gain profile uses only its fixed admission and replay guard.")
            parent = revision.manifest["parent"]
            actual = compile_private_gain_execution(parent_run_id=parent["run_id"],
                parent_verify_attempt_id=parent["attempt_id"], parent_receipt_sha256=parent["receipt_sha256"],
                asset_store=existing_private_gain_assets(self))
            if actual != revision:
                raise Conflict("The proposed gain does not match the exact completed private narrated parent.")
        else:
            with self.tx(False) as cx:
                previous = cx.execute("SELECT id,request_digest FROM v3_runs WHERE request_id=?", (request_id,)).fetchone()
                if previous:
                    if previous["request_digest"] != revision.digest:
                        raise Conflict("That submission identifier was used for a different execution revision.")
                    if verify_replay is not None:
                        verify_replay(cx, previous["id"])
                    return previous["id"]
        from .assets import AssetStore
        assets = (existing_private_gain_assets(self) if revision.compiler_version in _PRIVATE_PHYSICAL_VAULT
                  else AssetStore(self))
        for node in revision.nodes:
            source = node.request.get("source_revision_id")
            if source:
                asset = assets.get(source)
                if asset.kind != node.artifact_kind:
                    raise Conflict("A saved asset has the wrong media type for this node.")
                if (revision.compiler_version in SPEECH_COMPILERS or revision.compiler_version == NARRATED_EXPORT_COMPILER) and node.kind == "audio":
                    if not matches_raw_speech(asset, node.request["speech"]):
                        raise Conflict("The saved narration is not the raw artifact for this pinned speech request.")
                assets.path(asset, verify=True)
        if revision.compiler_version == DISSOLVE_COMPILER:
            from .private_dissolve_revision import compile_private_dissolve_execution

            # Even an internally constructed, self-consistent envelope is
            # not an authority for a new transition. Reopen/probe the actual
            # pinned edit and recompute its recipe before the SQLite writer.
            saved_edit = revision.manifest["measured_edit"]
            verified = compile_private_dissolve_execution(saved_edit["revision_id"],
                edit_sha256=saved_edit["sha256"], expected_recipe_sha256=revision.manifest["recipe_sha256"],
                asset_store=assets)
            if verified != revision:
                raise Conflict("The proposed private dissolve does not match the actual retained edit and recipe.")
        rid, document = str(uuid.uuid4()), canonical(revision.to_dict())
        # Gain writers hold the app installer flock through commit. Only
        # bounded file hashes (no media tools) recheck custody in this writer.
        admission_guard = (self._gain_file_write_guard() if revision.compiler_version in _PRIVATE_PHYSICAL_VAULT
                           else nullcontext())
        with admission_guard, self.tx(share_reads=gain_execution or narrated_dissolve) as cx:
            if gain_admission:
                _guard_gain_parent_rows(cx, revision, root=self.root)
            elif gain_execution:
                parked = require_parked_gain_predecessor(cx, self.root, revision)
                require_parked_gain_bytes(assets, parked)
            elif narrated_dissolve:
                require_complete_parent_rows(self, cx, revision, assets=assets)
            previous = cx.execute("SELECT id,request_digest FROM v3_runs WHERE request_id=?", (request_id,)).fetchone()
            if previous:
                if previous["request_digest"] != revision.digest:
                    raise Conflict("That submission identifier was used for a different execution revision.")
                if gain_admission and not is_parked_gain_admission(cx, previous["id"]):
                    raise Conflict("The saved gain admission is no longer safely parked.")
                if verify_replay is not None:
                    verify_replay(cx, previous["id"])
                return previous["id"]
            if revision.compiler_version == DISSOLVE_COMPILER:
                from .private_dissolve_revision import _guard_dissolve_input_rows

                _guard_dissolve_input_rows(cx, revision)
            if precondition is not None:
                precondition(cx)
            cx.execute("INSERT OR IGNORE INTO v3_execution_revisions(id,digest,document) VALUES (?,?,?)",
                       (revision.revision_id, revision.digest, document))
            saved = cx.execute("SELECT document FROM v3_execution_revisions WHERE id=?", (revision.revision_id,)).fetchone()
            if saved[0] != document:
                raise Conflict("The saved execution revision failed its immutable identity check.")
            if gain_admission:
                cx.execute("INSERT INTO v3_runs(id,revision_id,request_id,request_digest,state,public_error) "
                           "VALUES (?,?,?,?,'hold',?)",
                           (rid, revision.revision_id, request_id, revision.digest, GAIN_PARK_REASON))
            else:
                cx.execute("INSERT INTO v3_runs(id,revision_id,request_id,request_digest,state) VALUES (?,?,?,?,'queued')",
                           (rid, revision.revision_id, request_id, revision.digest))
            for ordinal, node in enumerate(revision.nodes):
                cx.execute("INSERT INTO v3_nodes(run_id,node_id,ordinal,kind,state,request_digest,dependencies) "
                           "VALUES (?,?,?,?,'pending',?,?)",
                           (rid, node.node_id, ordinal, node.kind, digest_json(node.to_dict()), canonical(node.dependencies)))
            self._event(cx, rid, "admitted", GAIN_PARK_EVENT if gain_admission else
                        "Offline execution admitted; no provider purchase is authorized.")
            if on_new_run is not None:
                on_new_run(cx, rid)
        return rid

    def load_revision(self, run_id) -> ExecutionRevision:
        with self.tx(False) as cx:
            return self._read_revision(cx, run_id)

    def _read_revision(self, cx, run_id):
        # Restore's read-only graph facade intentionally borrows this method
        # without constructing a worker. Only the concrete store opts in.
        private_compiler = self._private_compiler if type(self) is V3Store else None
        row = cx.execute("SELECT e.id,e.document,e.digest,r.request_digest FROM v3_execution_revisions e JOIN v3_runs r "
                         "ON r.revision_id=e.id WHERE r.id=?", (run_id,)).fetchone()
        if row is None:
            raise Conflict("The execution run is unavailable in this workspace.")
        try:
            document = json.loads(row["document"], object_pairs_hook=_unique_archive_keys)
            if isinstance(document, dict):
                versions = (document.get("schema_version"), document.get("compiler_version"))
                versions_identified = all(isinstance(v, str) and v.strip() for v in versions)
                if (versions_identified and (versions[0] != EXECUTION_SCHEMA or (
                        versions[1] not in SUPPORTED_COMPILERS
                        and not (private_compiler is not None and versions[1] == private_compiler)))):
                    # Do not interpret unknown graphs. Only classify records whose
                    # shared immutable envelope and tenant binding we can verify.
                    # Keep the supported reader's semantics unchanged. A key
                    # hidden by JSON's last-value-wins behavior is not proof
                    # of a trustworthy future-version envelope, at any depth.
                    metadata = {"revision_id", "digest", "provider_dispatch_authorized", "production_qualified"}
                    if (document.get("scope") == self.scope.to_dict()
                            and document.get("provider_dispatch_authorized") is False
                            and document.get("production_qualified") is False
                            and document.get("revision_id") == row["id"] == "execution_" + row["digest"]
                            and document.get("digest") == row["digest"] == row["request_digest"]
                            and digest_json({k: v for k, v in document.items() if k not in metadata}) == row["digest"]):
                        raise UnsupportedSavedRevision("A compatible reader is required for this saved execution revision.")
                    raise ValueError()
            if (private_compiler is not None and isinstance(document, dict)
                    and document.get("compiler_version") == private_compiler):
                revision = _PRIVATE_NATIVE_READERS[private_compiler].from_dict(document)
            else:
                revision = read_supported_revision(document)
            if (revision.digest != row["digest"] or row["request_digest"] != revision.digest
                    or row["id"] != revision.revision_id or revision.scope != self.scope):
                raise ValueError()
            return revision
        except (ValueError, TypeError, KeyError, RecursionError):
            raise Conflict("The saved execution version is unsupported or its identity changed. Restore compatible evidence.") from None

    def list_runs(self):
        with self.tx(False) as cx:
            pin = "CASE WHEN json_valid(e.document) THEN json_extract(e.document,'$.compiler_version') END"
            condition, params = (f"({pin}) IS ?", (self._private_compiler,)) if self._private_compiler is not None else (
                " AND ".join(f"({pin}) IS NOT ?" for _ in _PRIVATE_NATIVE_READERS), tuple(_PRIVATE_NATIVE_READERS))
            return [dict(row) for row in cx.execute(
                "SELECT r.id,r.revision_id,r.state,r.cancel_requested,r.created,r.updated FROM v3_runs r "
                "JOIN v3_execution_revisions e ON e.id=r.revision_id WHERE " + condition
                + " ORDER BY r.created DESC,r.rowid DESC LIMIT 100", params)]

    def lookup_request(self, request_id):
        with self.tx(False) as cx:
            row = cx.execute("SELECT id,revision_id,request_digest,state FROM v3_runs WHERE request_id=?", (request_id,)).fetchone()
            if row is None or not self._compiler_visible(self._saved_compiler(cx, row["id"])):
                return None
            return dict(row)

    def artifact_for_run(self, run_id, asset_id):
        revision = self.load_revision(run_id)
        node = next((n for n in revision.nodes if n.asset_id == asset_id), None)
        if node is None:
            return None
        with self.tx(False) as cx:
            row = cx.execute("SELECT asset_revision_id FROM v3_nodes WHERE run_id=? AND node_id=? AND state='done'",
                             (run_id, node.node_id)).fetchone()
        return row[0] if row else None

    def has_artifact(self, run_id, revision_id):
        with self.tx(False) as cx:
            if not self._compiler_visible(self._saved_compiler(cx, run_id)):
                return False
            return cx.execute("SELECT 1 FROM v3_nodes WHERE run_id=? AND asset_revision_id=? AND state='done'",
                              (run_id, revision_id)).fetchone() is not None

    def get_run(self, run_id, *, include_offline_recovery=False):
        with self.tx(False) as cx:
            row = cx.execute("SELECT id,revision_id,state,cancel_requested,public_error,created,updated FROM v3_runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                return None
            compiler = self._saved_compiler(cx, run_id)
            if not self._compiler_visible(compiler):
                return None
            result = dict(row)
            result["nodes"] = [dict(n) for n in cx.execute(
                "SELECT node_id,kind,state,asset_revision_id,reason,generation FROM v3_nodes WHERE run_id=? ORDER BY ordinal", (run_id,))]
            result["events"] = [dict(n) for n in cx.execute(
                "SELECT node_id,kind,detail,created FROM v3_events WHERE run_id=? ORDER BY id DESC LIMIT 50", (run_id,))]
            result["attempt_count"] = cx.execute("SELECT count(*) FROM v3_attempts WHERE run_id=?", (run_id,)).fetchone()[0]
            barrier = self._plan_barrier(cx, run_id)
            if (include_offline_recovery is True and self.scope.account_id == "owner"
                    and self._private_compiler is None):
                resume_hold = self._resume_hold(cx, run_id, row["state"], compiler, lambda: barrier)
                financial_hold = self._offline_recovery_financial_hold(cx, run_id)
                # A persisted quote barrier can project a queued run as held.
                # Explain that visible hold without changing the write order.
                reason = resume_hold
                if barrier and row["state"] != "review" and not row["cancel_requested"] and (
                        reason is None or reason[0] == "RUN_NOT_HELD"):
                    reason = ("ORIGINAL_APPROVAL_HELD", barrier)
                if reason is None:
                    reason = financial_hold
                code, message = reason or ("READY_LOCAL_RESUME",
                                           "Saved work is eligible for local resume. No new provider request; the server checks again before queueing.")
                result["recovery"] = {"schema_version": "cutline.offline-run-recovery.v1",
                                      "local_resume": {"eligible": reason is None, "reason_code": code,
                                                       "message": message, "may_start_paid_work": False}}
        if barrier:
            result["public_error"] = barrier
            if not result["cancel_requested"] and result["state"] != "review":
                result["state"] = "hold"
        elif isinstance(result["public_error"], str) and result["public_error"].startswith(
                ("SPEECH_WINDOW_SHORT: The ", "SPEECH_WINDOW_EXTRA_SILENCE: The ")):
            from .caption_hold import current_public_hold
            result["public_error"] = current_public_hold(result)
        # Keep existing-client booleans except for the disabled-worker drift.
        blocked = (self._private_compiler is not None or bool(barrier)
                   or self._long_silent_resume_unavailable(compiler) or any(
                       n["state"] in ("dispatching", "accepted", "uncertain")
                       or (n["reason"] or "").startswith("ATTEMPT_LIMIT_REACHED") for n in result["nodes"]))
        result.update({"api_version": "cutline.api.v3", "execution_schema": "cutline.execution.v1", "mode": "offline",
                       "provider_dispatch_authorized": False, "production_qualified": False,
                       "creative_quality": "inconclusive", "cancel_requested": bool(result["cancel_requested"]),
                       "actions": {"resume": result["state"] in ("hold", "cancelled") and not blocked,
                                   "cancel": self._private_compiler != GAIN_COMPILER and
                                             result["state"] not in ("review", "cancelled") and not result["cancel_requested"]}})
        return result

    def completed_assets(self, run_id):
        names = {n.node_id: n.asset_id for n in self.load_revision(run_id).nodes}
        with self.tx(False) as cx:
            return {names[row["node_id"]]: row["asset_revision_id"] for row in cx.execute(
                "SELECT node_id,asset_revision_id FROM v3_nodes WHERE run_id=? AND state='done'", (run_id,))}

    def _verified_graph_rows(self,cx,rid, *, worker_claim=False):
        """The reader, durable revision and materialized queue must agree before mutation."""
        revision = self._read_revision(cx,rid)
        if worker_claim and revision.compiler_version == GAIN_COMPILER:
            # Admission is not render readiness. No worker may claim even
            # a bound input until an exact gain Render/Verify is installed.
            raise UnsupportedSavedRevision("Private gain has an admission record only.")
        if worker_claim and not self._compiler_visible(revision.compiler_version):
            raise UnsupportedSavedRevision("The private claimed-export worker cannot claim an ordinary execution.")
        if worker_claim and revision.compiler_version in _PRIVATE_GAIN_WRITERS:
            if not self._owns_private_gain_tick(revision.compiler_version):
                raise UnsupportedSavedRevision("The dedicated private gain worker is unavailable.")
            from .private_gain_execution_revision import require_parked_gain_predecessor

            require_parked_gain_predecessor(cx, self.root, revision)
        if worker_claim and revision.compiler_version == NARRATED_DISSOLVE_COMPILER:
            if not self._owns_private_gain_tick(NARRATED_DISSOLVE_COMPILER):
                raise UnsupportedSavedRevision("The dedicated private narrated dissolve worker is unavailable.")
            from .private_narrated_dissolve_revision import require_complete_parent_rows

            require_complete_parent_rows(self, cx, revision)
        if (worker_claim and revision.compiler_version == LONG_SILENT_COMPILER and not self._long_silent_worker):
            raise UnsupportedSavedRevision("This worker does not accept the saved private long-silence profile.")
        rows = cx.execute("SELECT * FROM v3_nodes WHERE run_id=? ORDER BY ordinal",(rid,)).fetchall()
        expected = {node.node_id:node for node in revision.nodes}
        try:
            if len(rows) != len(expected):
                raise ValueError()
            for row in rows:
                spec = expected[row["node_id"]]
                if (row["kind"] != spec.kind or row["request_digest"] != digest_json(spec.to_dict())
                        or json.loads(row["dependencies"]) != list(spec.dependencies)):
                    raise ValueError()
        except (ValueError, TypeError, KeyError, IndexError, RecursionError):
            raise Conflict("The materialized queue does not match its saved execution graph.") from None
        return rows

    def recover_interrupted(self):
        """Only call while holding the worker's exclusive workspace file lock."""
        with self.tx() as cx:
            rows = cx.execute("SELECT n.run_id,n.node_id,n.state,n.claim_token,r.revision_id,r.cancel_requested "
                              "FROM v3_nodes n JOIN v3_runs r ON r.id=n.run_id "
                              "WHERE n.state IN ('running','dispatching') OR "
                              "(n.state='accepted' AND n.claim_token NOT LIKE 'parked:%')").fetchall()
            compatible = set()
            for rid in {row["run_id"] for row in rows}:
                try:
                    self._verified_graph_rows(cx, rid, worker_claim=True)
                except Conflict:
                    continue  # Never reset attempts on an opaque, disabled or unverified graph.
                compatible.add(rid)
            for row in rows:
                rid, nid = row["run_id"], row["node_id"]
                if rid not in compatible:
                    continue
                if row["state"] == "accepted":
                    # Older readers used identical bare UUIDs for parked and
                    # active accepted claims. Under the exclusive worker lock,
                    # retire either once, strictly on its matched receipt row.
                    # Do not rotate unrelated attempts or infer a new delivery.
                    old = row["claim_token"]
                    if not re.fullmatch(r"(?:poll:)?[0-9a-f]{32}", old):
                        continue
                    saved = cx.execute("SELECT id FROM v3_attempts WHERE run_id=? AND node_id=? AND revision_id=? "
                                       "AND state='accepted' AND transport='synthetic_offline' "
                                       "AND receipt IS NOT NULL AND claim_token=? LIMIT 2",
                                       (rid, nid, row["revision_id"], old)).fetchall()
                    if len(saved) != 1:
                        continue
                    token = "parked:" + uuid.uuid4().hex
                    cx.execute("UPDATE v3_nodes SET claim_token=? WHERE run_id=? AND node_id=?",
                               (token, rid, nid))
                    cx.execute("UPDATE v3_attempts SET claim_token=? WHERE id=?", (token, saved[0]["id"]))
                    cx.execute("UPDATE v3_runs SET state='hold',public_error='An accepted offline operation is "
                               "awaiting its result.',updated=unixepoch() WHERE id=? AND state='running'", (rid,))
                    self._event(cx, rid, "poll_retired", "Prior worker fenced; original operation retained.", nid)
                elif row["state"] == "dispatching":
                    message = "A submission may have been accepted; reconciliation is required before any new attempt."
                    cx.execute("UPDATE v3_nodes SET state='uncertain',reason=? WHERE run_id=? AND node_id=?", (message, rid, nid))
                    cx.execute("UPDATE v3_attempts SET state='uncertain',updated=unixepoch() WHERE run_id=? AND node_id=? AND state='dispatching'", (rid, nid))
                    cx.execute("UPDATE v3_runs SET state='hold',public_error=?,updated=unixepoch() WHERE id=?", (message, rid))
                    self._event(cx, rid, "uncertain", message, nid)
                elif self._private_compiler is not None:
                    # A native candidate must have completed under its own
                    # active claim; an interrupted spool is never adopted.
                    message = "PRIVATE_NATIVE_INTERRUPTED: Open a fresh private execution."
                    state = "cancelled" if row["cancel_requested"] else "failed"
                    cx.execute("UPDATE v3_nodes SET state=?,reason=?,claim_token=NULL WHERE run_id=? AND node_id=?",
                               (state, message, rid, nid))
                    cx.execute("UPDATE v3_attempts SET state='interrupted',updated=unixepoch() "
                               "WHERE run_id=? AND node_id=? AND state='running'", (rid, nid))
                    cx.execute("UPDATE v3_runs SET state='hold',public_error=?,updated=unixepoch() WHERE id=?",
                               (message, rid))
                    self._event(cx, rid, "private_native_interrupted", message, nid)
                else:
                    state = "cancelled" if row["cancel_requested"] else "pending"
                    cx.execute("UPDATE v3_nodes SET state=?,claim_token=NULL WHERE run_id=? AND node_id=?", (state, rid, nid))
                    cx.execute("UPDATE v3_attempts SET state='interrupted',updated=unixepoch() WHERE run_id=? AND node_id=? AND state='running'", (rid, nid))
                    if not row["cancel_requested"]:
                        cx.execute("UPDATE v3_runs SET state='queued',updated=unixepoch() WHERE id=? AND NOT EXISTS "
                                   "(SELECT 1 FROM v3_nodes WHERE run_id=? AND state IN ('accepted','uncertain','failed'))",
                                   (rid, rid))
                    self._event(cx, rid, "local_recovery", "Interrupted local work is eligible to resume from verified assets.", nid)
            for rid in compatible:
                self._finish(cx, rid)

    def _receipt_claim(self, cx, run, node, rows, accepted_kinds):
        """Recover only the original dispatched attempt, never a purchase grant.

        The ledger commit can outlive an interrupted write to the graph. A
        synchronous bookkeeping marker is not a pollable operation: in this
        case only an already registered output can finish the attempt.
        """
        rid, nid = run["id"], node["node_id"]
        attempt = cx.execute("SELECT * FROM v3_attempts WHERE run_id=? AND node_id=? "
                             "AND transport='synthetic_offline' AND state=? AND claim_token=?",
                             (rid, nid, node["state"], node["claim_token"])).fetchone()
        if (not attempt or attempt["revision_id"] != run["revision_id"]
                or digest_json(self._materialize(cx, run, node, rows)) != attempt["request_digest"]):
            raise Conflict("The saved operation no longer matches its inputs.")
        aid = attempt["id"]
        receipt = attempt["receipt"]
        if self._fixture_plan_digest:
            if not self._fixture_receipt:
                return None
            recorded = self._fixture_receipt(cx, rid, nid)
            if receipt and recorded != receipt:
                raise Conflict("The original receipt does not match the plan.")
            receipt = recorded
        if not receipt:
            if node["state"] == "accepted":
                raise Conflict("The saved receipt is missing.")
            return None

        local = cx.execute("SELECT 1 FROM v3_assets WHERE producer_attempt_id=? AND producer_node_id=?",
                           (aid, nid)).fetchone() is not None
        synchronous = receipt == "fixture:" + aid
        if synchronous:
            if node["state"] != "uncertain" or not local:
                return None  # No saved delivery. Keep the original uncertain hold.
        elif not _RECEIPT.fullmatch(receipt):
            raise Conflict("The operation identifier is not pollable.")
        elif node["state"] == "uncertain":
            self._save_receipt(cx, rid, nid, aid, receipt)

        if not local:
            if node["kind"] not in accepted_kinds:
                return None
            # A transport may have a longer durable waiting period than the
            # graph. Do not consume a graph claim for a known non-read. Local
            # immutable output remains independently recoverable.
            if self._fixture_poll_ready is not None:
                eligible, reason = self._fixture_poll_ready(cx, rid, nid, aid, receipt)
                if not eligible:
                    if reason is not None:
                        self._operation_hold(cx, rid, nid, reason)
                    return None
        kind = "asset_resume" if local else "poll_claim"
        count, last = cx.execute("SELECT count(*),max(created) FROM v3_events "
                                 "WHERE run_id=? AND node_id=? AND kind=?", (rid, nid, kind)).fetchone()
        if count >= (MAX_LOCAL_ATTEMPTS if local else len(POLL_DELAYS)):
            self._operation_hold(cx, rid, nid, "RECOVERY_LIMIT_REACHED: Review the saved attempt; "
                                 "automatic recovery stopped without resubmission.")
            return None
        # Historical events persist whole UTC seconds, including on upgrade.
        # Measure from the *end* of that second, not its beginning. A poll at
        # xx:00.99 must not be retried at xx:01.01 on a one-second delay.
        now = time.time()
        if not local and count and now < last + 1 + POLL_DELAYS[count]:
            return None

        token = ("" if synchronous else "poll:") + uuid.uuid4().hex
        state = "dispatching" if synchronous else "accepted"
        cx.execute("UPDATE v3_attempts SET state=?,claim_token=?,updated=unixepoch() WHERE id=?",
                   (state, token, aid))
        cx.execute("UPDATE v3_nodes SET state=?,claim_token=?,generation=generation+1,reason=NULL "
                   "WHERE run_id=? AND node_id=?", (state, token, rid, nid))
        detail = "Verify already saved output." if local else "Accepted operation selected for polling."
        cx.execute("INSERT INTO v3_events(run_id,node_id,kind,detail,created) VALUES (?,?,?,?,?)",
                   (rid, nid, kind, detail, int(now)))
        return Claim(rid, run["revision_id"], nid, aid, token, attempt["request_digest"],
                     node["request_digest"], "asset_resume" if local else state, None if local else receipt)

    @staticmethod
    def _operation_hold(cx, rid, nid, message):
        cx.execute("UPDATE v3_nodes SET reason=? WHERE run_id=? AND node_id=? AND reason IS NOT ?",
                   (message, rid, nid, message))
        if not V3Store._plan_barrier(cx, rid):
            cx.execute("UPDATE v3_runs SET state='hold',public_error=?,updated=unixepoch() WHERE id=? "
                       "AND (state!='hold' OR public_error IS NOT ?)", (message, rid, message))

    def claim_next(self, run_id=None, *, accepted_kinds=()) -> Claim | None:
        with self.tx() as cx:
            if run_id:
                runs = cx.execute("SELECT * FROM v3_runs WHERE id=?", (run_id,)).fetchall()
            else:
                # Durable round robin: service order survives worker restarts.
                runs = cx.execute("SELECT r.* FROM v3_runs r LEFT JOIN (SELECT run_id,max(id) AS turn "
                                  "FROM v3_events WHERE kind IN ('admitted','local_claim','poll_claim','asset_resume') "
                                  "GROUP BY run_id) t ON t.run_id=r.id ORDER BY t.turn,r.rowid").fetchall()
            for run in runs:
                # A normal local worker cannot pick a reserved cohort, nor can
                # a plan-bound worker accidentally consume a different run.
                plan = cx.execute("SELECT detail FROM v3_events WHERE run_id=? AND kind='plan_reserved' LIMIT 1",
                                  (run["id"],)).fetchone()
                if (plan[0] if plan else None) != self._fixture_plan_digest:
                    continue
                try:
                    rows = self._verified_graph_rows(cx,run["id"], worker_claim=True)
                except UnsupportedSavedRevision:
                    continue  # Preserve future records; the versioned API reports the explicit safe hold.
                except (Conflict, ValueError, TypeError, KeyError, IndexError, RecursionError):
                    message = "EXECUTION_RECORD_INVALID: This saved execution needs a compatible, intact revision before resuming."
                    cx.execute("UPDATE v3_runs SET state='hold',public_error=? WHERE id=?", (message, run["id"]))
                    continue
                states = {n["node_id"]: n["state"] for n in rows}
                changed = bool(plan) and self._plan_barrier(cx, run["id"], latch_expiry=True) is not None
                outstanding = any(state in ("accepted", "dispatching", "uncertain") for state in states.values())
                for node in rows:
                    if node["state"] == "accepted" or (plan and node["state"] == "uncertain"):
                        try:
                            claim = self._receipt_claim(cx, run, node, rows, accepted_kinds)
                        except (Conflict, ValueError, TypeError, KeyError, IndexError, RecursionError):
                            self._operation_hold(cx, run["id"], node["node_id"],
                                "RECEIPT_EVIDENCE_INVALID: Restore original operation evidence before recovery.")
                            break
                        if claim:
                            return claim
                        continue
                    # One outstanding submission at a time. Independent local
                    # silence can proceed during a wait, never during a plan hold.
                    independent = (node["kind"] == "silence" and accepted_kinds and
                                   "accepted" in states.values() and "uncertain" not in states.values())
                    if (changed or node["state"] != "pending" or run["cancel_requested"]
                            or (not independent and (outstanding or run["state"] not in ("queued", "running")))
                            or any(states.get(d) != "done" for d in json.loads(node["dependencies"]))):
                        continue
                    token, aid = uuid.uuid4().hex, str(uuid.uuid4())
                    attempts = cx.execute("SELECT count(*) FROM v3_attempts WHERE run_id=? AND node_id=?",
                                          (run["id"], node["node_id"])).fetchone()[0]
                    if attempts >= MAX_LOCAL_ATTEMPTS:
                        message = "ATTEMPT_LIMIT_REACHED: This local node needs operator review before a new execution revision."
                        cx.execute("UPDATE v3_nodes SET state='failed',reason=? WHERE run_id=? AND node_id=?",
                                   (message, run["id"], node["node_id"]))
                        cx.execute("UPDATE v3_runs SET state='hold',public_error=? WHERE id=?", (message, run["id"]))
                        self._event(cx, run["id"], "attempt_limit", message, node["node_id"])
                        break
                    try:
                        materialized = self._materialize(cx, run, node, rows)
                    except (Conflict, TypeError, ValueError, KeyError):
                        message = "INPUT_EVIDENCE_UNAVAILABLE: Restore the original saved input revisions before resuming."
                        cx.execute("UPDATE v3_runs SET state='hold',public_error=? WHERE id=?", (message, run["id"]))
                        break
                    request_digest = digest_json(materialized)
                    cx.execute("INSERT INTO v3_attempts(id,run_id,node_id,revision_id,claim_token,request_digest,request_json,state) "
                               "VALUES (?,?,?,?,?,?,?,'running')",
                               (aid, run["id"], node["node_id"], run["revision_id"], token, request_digest, canonical(materialized)))
                    cx.execute("UPDATE v3_nodes SET state='running',claim_token=?,generation=generation+1,reason=NULL "
                               "WHERE run_id=? AND node_id=?", (token, run["id"], node["node_id"]))
                    if not outstanding:
                        cx.execute("UPDATE v3_runs SET state='running',public_error=NULL,updated=unixepoch() WHERE id=?", (run["id"],))
                    self._event(cx, run["id"], "local_claim", "Node claimed with a durable fencing token.", node["node_id"])
                    return Claim(run["id"], run["revision_id"], node["node_id"], aid, token,
                                 request_digest, node["request_digest"], "running")
                self._finish(cx, run["id"])
        return None

    @staticmethod
    def _materialize(cx, run, node, rows):
        by_id = {row["node_id"]: row for row in rows}
        ancestors = set()
        def visit(node_id):
            if node_id in ancestors:
                return
            ancestors.add(node_id)
            for dep in json.loads(by_id[node_id]["dependencies"]):
                visit(dep)
        for dep in json.loads(node["dependencies"]):
            visit(dep)
        document = cx.execute("SELECT document FROM v3_execution_revisions WHERE id=?", (run["revision_id"],)).fetchone()[0]
        spec = next(n for n in json.loads(document)["nodes"] if n["node_id"] == node["node_id"])
        revisions = {by_id[n]["asset_revision_id"] for n in ancestors}
        if source := spec["request"].get("source_revision_id"):
            revisions.add(source)
        assets = []
        for revision in sorted(revisions):
            row = cx.execute("SELECT revision_id,sha256,kind,size_bytes,metadata_json FROM v3_assets WHERE revision_id=?", (revision,)).fetchone()
            if row is None:
                raise Conflict("A concrete request is missing immutable input evidence.")
            assets.append({"revision_id": row["revision_id"], "sha256": row["sha256"], "kind": row["kind"],
                           "size_bytes": row["size_bytes"], "metadata_digest": digest_json(json.loads(row["metadata_json"]))})
        return {"schema_version": "cutline.node-request.v1", "execution_revision_id": run["revision_id"],
                "node_digest": node["request_digest"], "input_assets": assets, "provider_dispatch_authorized": False}

    @staticmethod
    def _current(cx, claim, allowed):
        row = cx.execute("SELECT n.state,n.claim_token,n.request_digest,r.revision_id,r.cancel_requested "
                         "FROM v3_nodes n JOIN v3_runs r ON r.id=n.run_id WHERE n.run_id=? AND n.node_id=?",
                         (claim.run_id, claim.node_id)).fetchone()
        attempt = cx.execute("SELECT claim_token,revision_id,request_digest,state FROM v3_attempts WHERE id=? AND run_id=? AND node_id=?",
                             (claim.attempt_id, claim.run_id, claim.node_id)).fetchone()
        if (row is None or attempt is None or row["state"] not in allowed or row["claim_token"] != claim.token
                or not isinstance(claim.token, str) or claim.token.startswith("parked:")
                or row["revision_id"] != claim.revision_id or row["request_digest"] != claim.node_digest
                or tuple(attempt) != (claim.token, claim.revision_id, claim.request_digest, row["state"])):
            raise Conflict("The execution claim changed; this stale result cannot commit.")
        return row

    @staticmethod
    def _requires_requote(cx, run_id):
        # Use the full immutable history, not the latest 50 public events.
        return cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='plan_requote' LIMIT 1",
                          (run_id,)).fetchone() is not None

    @staticmethod
    def _plan_barrier(cx, run_id, *, latch_expiry=False):
        """One decision for durable worker claims, public actions and resume.

        Expiry and cancellation fence *new* purchases only. Recovery of an
        outstanding receipt or remaining local render steps must stay possible.
        """
        events = dict(cx.execute(
            "SELECT kind,detail FROM v3_events WHERE run_id=? AND kind IN "
            "('plan_reserved','plan_requote','cancel_requested')", (run_id,)))
        if "plan_reserved" not in events:
            return None
        reason = None
        if "plan_requote" in events:
            reason = _EXPIRED_PLAN if events["plan_requote"] == _EXPIRED_PLAN else "The plan changed."
        elif cx.execute("SELECT 1 FROM v3_spend_reservations WHERE run_id=? AND receipt_ref IS NULL "
                        "AND state IN ('released','settled','corrected') LIMIT 1", (run_id,)).fetchone():
            # A proven-unsent release is not the same as a delivered, free
            # operation with a receipt. The original approval is consumed.
            reason = "A reserved request was reconciled without a delivery receipt."
        else:
            prepared = cx.execute("SELECT quote_json FROM v3_spend_reservations "
                                  "WHERE run_id=? AND state='prepared' LIMIT 1", (run_id,)).fetchone()
            if not prepared:
                return None
            if "cancel_requested" in events:
                reason = "The plan was cancelled with unsent reservations."
            else:
                # All requests in an admitted cohort have the same validity.
                # The dispatch gate still verifies every original quote.
                try:
                    expires = json.loads(prepared[0])["expires_at"]
                    if type(expires) is not int:
                        raise ValueError()
                    if int(time.time()) >= expires:
                        reason = _EXPIRED_PLAN
                        # A worker can observe expiry before it obtains a claim.
                        # Latch only on write paths; status reads stay read-only.
                        if latch_expiry:
                            V3Store._event(cx, run_id, "plan_requote", reason)
                except (KeyError, TypeError, ValueError):
                    reason = "The original quote cannot be verified."
        if reason:
            return reason + " Reconcile outstanding requests and review a new quote before any new purchase."
        return None

    @staticmethod
    def _finish(cx, run_id):
        run = cx.execute("SELECT cancel_requested FROM v3_runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            return
        states = [row[0] for row in cx.execute("SELECT state FROM v3_nodes WHERE run_id=?", (run_id,))]
        message = V3Store._plan_barrier(cx, run_id, latch_expiry=True)
        if not run["cancel_requested"] and message:
            # A re-quote is a durable financial fence, not a transient worker
            # state. Polling/recovery may save receipts or artifacts, never
            # clear the hold or make another node eligible.
            cx.execute("UPDATE v3_runs SET state='hold',public_error=?,updated=unixepoch() WHERE id=? "
                       "AND (state!='hold' OR public_error IS NOT ?)", (message, run_id, message))
        elif states and all(s == "done" for s in states) and not run["cancel_requested"]:
            cx.execute("UPDATE v3_runs SET state='review',public_error=NULL,updated=unixepoch() "
                       "WHERE id=? AND (state IS NOT 'review' OR public_error IS NOT NULL)", (run_id,))
        elif run["cancel_requested"] and not any(s in ("running", "dispatching", "accepted", "uncertain") for s in states):
            cx.execute("UPDATE v3_runs SET state='cancelled',updated=unixepoch() "
                       "WHERE id=? AND state IS NOT 'cancelled'", (run_id,))

    def reusable_asset(self, claim):
        if self._private_compiler == NARRATED_DISSOLVE_COMPILER:
            return None  # Both outputs must be produced by their current private attempt.
        with self.tx(False) as cx:
            if claim.state == "asset_resume":
                # Recovery-only claim. Never fall through to a submit handler.
                row = cx.execute("SELECT revision_id FROM v3_assets WHERE producer_attempt_id=? "
                                 "AND producer_node_id=?", (claim.attempt_id, claim.node_id)).fetchone()
                if not row:
                    raise Conflict("Restore the original delivery before recovery.")
                return row[0]
            row = cx.execute("SELECT a.revision_id FROM v3_assets a JOIN v3_attempts t ON a.producer_attempt_id=t.id "
                             "WHERE t.run_id=? AND t.node_id=? AND t.request_digest=? ORDER BY a.rowid DESC LIMIT 1",
                             (claim.run_id, claim.node_id, claim.request_digest)).fetchone()
        return row[0] if row else None

    def complete(self, claim, asset_revision_id):
        if self._private_compiler == GAIN_COMPILER:
            raise Conflict("Private gain has no compatible output writer.")
        from .assets import AssetStore
        assets = (existing_private_gain_assets(self) if self._private_compiler in _PRIVATE_DEDICATED_TICK
                  else AssetStore(self))
        asset = assets.get(asset_revision_id)
        revision = self.load_revision(claim.run_id)
        if revision.compiler_version == GAIN_COMPILER:
            raise Conflict("Private gain has no compatible output writer.")
        node = next((n for n in revision.nodes if n.node_id == claim.node_id), None)
        if node is None or node.artifact_kind != asset.kind:
            raise Conflict("The completed asset does not match its execution node.")
        if ((revision.compiler_version in SPEECH_COMPILERS
             or revision.compiler_version == NARRATED_EXPORT_COMPILER) and node.kind == "audio"
                and not matches_raw_speech(asset, node.request["speech"])):
            raise Conflict("The completed narration does not match its pinned raw speech request.")
        assets.path(asset, verify=True)
        if revision.compiler_version in _PRIVATE_GAIN_WRITERS:
            from .private_gain_execution import gain_completion_preflight

            gain_completion_preflight(self, claim, revision, assets)
        with self.tx(share_reads=revision.compiler_version in _PRIVATE_NATIVE_READERS) as cx:
            current = self._current(cx, claim, ("running", "dispatching", "accepted"))
            if revision.compiler_version in _PRIVATE_NATIVE_READERS and current["cancel_requested"]:
                raise Conflict("The cancelled private native claim cannot complete.")
            saved = cx.execute("SELECT a.asset_id,a.producer_node_id,t.run_id,t.node_id,t.request_digest,t.revision_id "
                               "FROM v3_assets a LEFT JOIN v3_attempts t ON a.producer_attempt_id=t.id "
                               "WHERE a.revision_id=?", (asset_revision_id,)).fetchone()
            if saved is None:
                raise Conflict("The completed node has no saved asset evidence.")
            explicitly_bound = node.request.get("source_revision_id") == asset_revision_id
            matching_producer = tuple(saved) == (node.asset_id, claim.node_id, claim.run_id,
                                                claim.node_id, claim.request_digest, claim.revision_id)
            if not explicitly_bound and not matching_producer:
                raise Conflict("The output was not produced for this exact node request or explicitly bound as an input.")
            if revision.compiler_version == DISSOLVE_COMPILER and node.kind == "render":
                from .private_dissolve_export import require_dissolve_render_output

                require_dissolve_render_output(cx, claim, asset)
            if revision.compiler_version == NARRATED_EXPORT_COMPILER and node.kind == "render":
                from .private_claimed_export import _require_narrated_render_output

                _require_narrated_render_output(cx, claim, asset)
            if revision.compiler_version in _PRIVATE_GAIN_WRITERS:
                from .private_gain_execution import require_gain_completion

                require_gain_completion(self, cx, claim, revision, assets, asset)
            elif revision.compiler_version == NARRATED_DISSOLVE_COMPILER:
                from .private_narrated_dissolve_execution import require_narrated_dissolve_completion

                require_narrated_dissolve_completion(self, cx, claim, revision, assets, asset)
            elif revision.compiler_version in _PRIVATE_NATIVE_READERS and node.kind == "verify":
                from .private_claimed_export import _require_verified_output

                _require_verified_output(self, cx, claim, assets, asset)
            cx.execute("UPDATE v3_nodes SET state='done',asset_revision_id=?,reason=NULL WHERE run_id=? AND node_id=?",
                       (asset_revision_id, claim.run_id, claim.node_id))
            cx.execute("UPDATE v3_attempts SET state='completed',asset_revision_id=?,updated=unixepoch() WHERE id=?",
                       (asset_revision_id, claim.attempt_id))
            self._event(cx, claim.run_id, "completed", "Measured immutable node output saved.", claim.node_id)
            if claim.state in ("accepted", "asset_resume"):
                # Polling keeps a run held until the result really commits.
                # Never lift a financial hold or a sibling failure.
                if not self._plan_barrier(cx, claim.run_id):
                    cx.execute("UPDATE v3_runs SET state=CASE WHEN cancel_requested=0 THEN 'running' ELSE state END,"
                               "public_error=NULL,updated=unixepoch() WHERE id=? AND NOT EXISTS "
                               "(SELECT 1 FROM v3_nodes WHERE run_id=? AND state NOT IN ('pending','done','cancelled'))",
                               (claim.run_id, claim.run_id))
            if self._fixture_plan_digest and node.kind == "audio":
                rate = asset.metadata["sample_rate"]
                measured = (asset.metadata["sample_count"] * 30 + rate - 1) // rate
                if measured != node.request["audio"]["planned_duration_frames"]:
                    self._hold_plan(cx, claim.run_id)
            self._finish(cx, claim.run_id)

    def _hold_plan(self, cx, run_id):
        if not self._requires_requote(cx, run_id):
            self._event(cx, run_id, "plan_requote", "Preserve receipts and review a new quote for the changed plan.")
        self._finish(cx, run_id)

    def fail(self, claim, *, code="LOCAL_PROCESSING_FAILED", speech_window=None):
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}", code):
            code = "LOCAL_PROCESSING_FAILED"
        with self.tx() as cx:
            saved_compiler = self._saved_compiler(cx, claim.run_id)
            if saved_compiler in _PRIVATE_DEDICATED_TICK and self._private_compiler != saved_compiler:
                raise Conflict("Private execution cannot be changed by an ordinary worker.")
            row = self._current(cx, claim, ("running", "dispatching", "accepted"))
            unknown = row["state"] == "dispatching"
            state = "uncertain" if unknown else "accepted" if row["state"] == "accepted" else "failed"
            message = ("A submission outcome is unknown; reconcile the saved attempt before retrying." if unknown else
                       "The accepted operation is retained; resume may only poll that receipt." if state == "accepted" else
                       f"{code}: A local node stopped. Saved inputs were kept; review the issue before resuming.")
            status_message = message
            if speech_window is not None and row["state"] == "running" and not row["cancel_requested"]:
                from .caption_hold import checked_public_hold
                status_message = checked_public_hold(self, cx, claim, code, speech_window) or message
            token = ("parked:" if state == "accepted" else "") + uuid.uuid4().hex
            cx.execute("UPDATE v3_nodes SET state=?,reason=?,claim_token=? WHERE run_id=? AND node_id=?",
                       (state, message, token, claim.run_id, claim.node_id))
            cx.execute("UPDATE v3_attempts SET state=?,claim_token=?,updated=unixepoch() WHERE id=?",
                       (state, token, claim.attempt_id))
            cx.execute("UPDATE v3_runs SET state='hold',public_error=?,updated=unixepoch() WHERE id=?", (status_message, claim.run_id))
            self._event(cx, claim.run_id, state, message, claim.node_id)
            self._finish(cx, claim.run_id)

    def record_fixture_dispatch(self, claim):
        """Persist a synthetic transport boundary for offline fault tests only.

        This is explicitly not a financial authorization or a live adapter API.
        """
        with self.tx() as cx:
            if cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='plan_reserved' LIMIT 1",
                          (claim.run_id,)).fetchone():
                raise Conflict("A reserved plan needs a matching purchase and worker claim.")
            self._record_fixture_dispatch(cx, claim)

    def _record_fixture_dispatch(self, cx, claim):
        if self._saved_compiler(cx, claim.run_id) in _PRIVATE_DEDICATED_TICK:
            raise Conflict("Private gain execution has no dispatch transport.")
        row = self._current(cx, claim, ("running",))
        if row["cancel_requested"]:
            raise Conflict("Cancellation prevents a new submission.")
        cx.execute("UPDATE v3_nodes SET state='dispatching' WHERE run_id=? AND node_id=?", (claim.run_id, claim.node_id))
        cx.execute("UPDATE v3_attempts SET state='dispatching',transport='synthetic_offline',updated=unixepoch() WHERE id=?", (claim.attempt_id,))
        self._event(cx, claim.run_id, "fixture_dispatch", "Synthetic offline dispatch recorded; no provider purchase authorized.", claim.node_id)

    def accept_fixture(self, claim, receipt):
        if not isinstance(receipt, str) or not _RECEIPT.fullmatch(receipt):
            raise ValueError("The synthetic operation receipt is invalid.")
        with self.tx() as cx:
            if self._saved_compiler(cx, claim.run_id) in _PRIVATE_DEDICATED_TICK:
                raise Conflict("Private gain execution has no receipt transport.")
            self._current(cx, claim, ("dispatching", "accepted"))
            old = cx.execute("SELECT receipt,transport FROM v3_attempts WHERE id=?", (claim.attempt_id,)).fetchone()
            if old["transport"] != "synthetic_offline" or (old["receipt"] is not None and old["receipt"] != receipt):
                raise Conflict("An accepted operation cannot change its identity.")
            if self._fixture_plan_digest and (not self._fixture_receipt or
                    self._fixture_receipt(cx, claim.run_id, claim.node_id) != receipt):
                raise Conflict("The accepted operation does not match the plan receipt.")
            self._save_receipt(cx, claim.run_id, claim.node_id, claim.attempt_id, receipt)
            self._finish(cx, claim.run_id)

    def _save_receipt(self, cx, rid, nid, aid, receipt):
        if self._saved_compiler(cx, rid) in _PRIVATE_DEDICATED_TICK:
            raise Conflict("Private gain execution has no receipt transport.")
        # Retire the just-finished callback's authority even before the next poll.
        token = "parked:" + uuid.uuid4().hex
        cx.execute("UPDATE v3_nodes SET state='accepted',claim_token=?,reason=NULL WHERE run_id=? AND node_id=?",
                   (token, rid, nid))
        cx.execute("UPDATE v3_attempts SET state='accepted',receipt=?,claim_token=?,updated=unixepoch() WHERE id=?",
                   (receipt, token, aid))
        cx.execute("UPDATE v3_runs SET state='hold',public_error='An accepted offline operation is awaiting its result.',"
                   "updated=unixepoch() WHERE id=?", (rid,))
        self._event(cx, rid, "accepted", "Original synthetic operation receipt preserved for polling.", nid)

    def cancel(self, run_id):
        with self.tx() as cx:
            row = cx.execute("SELECT state,cancel_requested FROM v3_runs WHERE id=?", (run_id,)).fetchone()
            if row is None or not self._compiler_visible(self._saved_compiler(cx, run_id)):
                raise Conflict("The execution run is unavailable in this workspace.")
            if self._private_compiler == GAIN_COMPILER:
                raise Conflict("This admission-only private gain cannot change its parked state.")
            if row["state"] == "review":
                raise Conflict("This offline execution has already finished.")
            if row["cancel_requested"]:
                return
            cx.execute("UPDATE v3_runs SET cancel_requested=1,updated=unixepoch() WHERE id=?", (run_id,))
            cx.execute("UPDATE v3_nodes SET state='cancelled' WHERE run_id=? AND state IN ('pending','failed')", (run_id,))
            self._event(cx, run_id, "cancel_requested", "New work cancelled. Completed assets and outstanding receipts are retained.")
            self._finish(cx, run_id)

    def _compiler_visible(self, compiler):
        if self._private_compiler is None:
            return compiler not in _PRIVATE_NATIVE_READERS
        return compiler == self._private_compiler

    @staticmethod
    def _is_private_native_run(cx, run_id):
        return V3Store._saved_compiler(cx, run_id) in _PRIVATE_NATIVE_READERS

    @staticmethod
    def _saved_compiler(cx, run_id):
        row = cx.execute("SELECT CASE WHEN json_valid(e.document) "
            "THEN json_extract(e.document,'$.compiler_version') END "
            "FROM v3_runs r JOIN v3_execution_revisions e ON e.id=r.revision_id WHERE r.id=?", (run_id,)).fetchone()
        return row[0] if row else None

    def _long_silent_resume_unavailable(self, compiler):
        return not self._long_silent_resume and compiler == LONG_SILENT_COMPILER

    def _require_long_silent_resume(self, cx, run_id):
        # Preserve the existing app precheck and its public response code.
        if self._long_silent_resume_unavailable(self._saved_compiler(cx, run_id)):
            raise Conflict("The compatible private offline long-render worker is not enabled.")

    def _offline_recovery_financial_hold(self, cx, run_id):
        # The run cohort and exact workspace/run spending are independent.
        cohort = cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='plan_reserved' LIMIT 1",
                            (run_id,)).fetchone()
        scope_key = f"{self.scope.account_id}/{self.scope.workspace_id}"
        spending = cx.execute("SELECT 1 FROM v3_spend_reservations WHERE scope=? AND run_id=? LIMIT 1",
                              (scope_key, run_id)).fetchone()
        if cohort:
            return ("ORIGINAL_PLAN_REVIEW_REQUIRED", "This saved approval needs its original recovery authority.")
        if spending:
            return ("ORIGINAL_SPEND_REVIEW_REQUIRED",
                    "Review this run's original spending record before using a local-only recovery action.")
        return None

    def _resume_hold(self, cx, run_id, state, compiler, read_barrier):
        """Read-only denial shared by the saved-state read and locked writer."""
        if state not in ("hold", "cancelled"):
            return "RUN_NOT_HELD", "Only a held or cancelled offline execution can resume."
        if compiler in _PRIVATE_NATIVE_READERS or self._private_compiler is not None:
            return "PRIVATE_REEXECUTION_REQUIRED", "An interrupted or held private native run needs a new private execution."
        if self._long_silent_resume_unavailable(compiler):
            return "LONG_SILENT_WORKER_UNAVAILABLE", "The compatible private offline long-render worker is not enabled."
        if barrier := read_barrier():
            return "ORIGINAL_APPROVAL_HELD", barrier
        if cx.execute("SELECT 1 FROM v3_nodes WHERE run_id=? AND state IN ('dispatching','accepted','uncertain')",
                      (run_id,)).fetchone():
            return ("ORIGINAL_OPERATION_UNRESOLVED",
                    "This run requires polling or reconciliation of its original operation; it cannot be resubmitted.")
        if cx.execute("SELECT 1 FROM v3_nodes WHERE run_id=? AND reason LIKE 'ATTEMPT_LIMIT_REACHED%'",
                      (run_id,)).fetchone():
            return ("LOCAL_ATTEMPT_LIMIT_REACHED",
                    "The local attempt limit is reached; review a new execution revision instead of resetting history.")
        return None

    def resume(self, run_id):
        with self.tx() as cx:
            row = cx.execute("SELECT state FROM v3_runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise Conflict("Only a held or cancelled offline execution can resume.")
            hold = self._resume_hold(cx, run_id, row["state"], self._saved_compiler(cx, run_id),
                                     lambda: self._plan_barrier(cx, run_id))
            if hold:
                raise Conflict(hold[1])
            self._queue_local_resume(cx, run_id)

    def _queue_local_resume(self, cx, run_id):
        # Caller holds the workspace writer after applying the policy guard.
        cx.execute("UPDATE v3_nodes SET state='pending',reason=NULL WHERE run_id=? AND state IN ('failed','cancelled')", (run_id,))
        cx.execute("UPDATE v3_runs SET state='queued',cancel_requested=0,public_error=NULL,updated=unixepoch() WHERE id=?", (run_id,))
        self._event(cx, run_id, "resume", "Offline local recovery requested; saved completed assets will be reused.")

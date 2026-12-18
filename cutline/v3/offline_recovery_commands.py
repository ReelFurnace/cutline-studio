"""Owner private off-line local Render recovery; no provider path."""
import json
import re
import sqlite3

from ..admission import AuthorityUnavailable
from ..db import Conflict
from .api import APIError, API_VERSION, fields
from .execution import COMPILER_VERSION, canonical, digest_json
from .store import MAX_LOCAL_ATTEMPTS

INTENT = "cutline.offline-render-recovery-intent.v1"
COMMAND = "cutline.offline-render-recovery-command.v1"
ACTION = "resume_local_render"
REQUEST = re.compile(r"rr_[a-f0-9]{32}")
SHA = re.compile(r"[a-f0-9]{64}")
TABLE = "v3_local_render_recovery_commands"
BINDING_EVENT = "local_render_recovery_committed"
RETRYABLE_RENDER_FAILURES = frozenset({"MEDIA_DISK_SPACE", "MEDIA_TIMEOUT"})
DDL = {TABLE: ("table", f"""CREATE TABLE {TABLE} (
    request_id TEXT PRIMARY KEY NOT NULL, run_id TEXT NOT NULL REFERENCES v3_runs(id),
    incarnation TEXT NOT NULL CHECK(length(incarnation)=64), command_sha TEXT NOT NULL CHECK(length(command_sha)=64),
    command_body TEXT NOT NULL CHECK(length(CAST(command_body AS BLOB)) BETWEEN 1 AND 4096),
    binding_event INTEGER NOT NULL UNIQUE REFERENCES v3_events(id),
    body TEXT NOT NULL CHECK(length(CAST(body AS BLOB)) BETWEEN 1 AND 4096),
    body_sha TEXT NOT NULL CHECK(length(body_sha)=64), UNIQUE(run_id,incarnation))""")}
for verb in ("UPDATE", "DELETE", "INSERT"):
    name = TABLE + "_guard_" + verb.lower()
    when = (f" WHEN EXISTS (SELECT 1 FROM {TABLE} WHERE request_id=NEW.request_id OR "
            "binding_event=NEW.binding_event OR (run_id=NEW.run_id AND incarnation=NEW.incarnation) OR rowid=NEW.rowid)"
            if verb == "INSERT" else "")
    DDL[name] = ("trigger", f"CREATE TRIGGER {name} BEFORE {verb} ON {TABLE}{when} "
                            "BEGIN SELECT RAISE(ABORT,'Local recovery commands are immutable'); END")


def unavailable():
    return APIError(404, "LOCAL_RECOVERY_COMMAND_UNAVAILABLE", "Local render recovery is unavailable.")


def held():
    return APIError(409, "LOCAL_RECOVERY_HELD", "This saved render is not eligible for this local recovery command.")


def stale():
    return APIError(409, "LOCAL_RECOVERY_STALE", "The checked recovery state changed. Check the exact saved command.")


def unknown():
    return APIError(503, "LOCAL_RECOVERY_OUTCOME_UNCONFIRMED", "Check the exact saved command without submitting a new one.")


def matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def layout(cx, *, create=False):
    rows = cx.execute("SELECT name,type,sql FROM sqlite_schema WHERE name=? OR tbl_name=? "
                      "OR name GLOB ? LIMIT ?", (TABLE, TABLE, TABLE + "_*", len(DDL) + 4)).fetchall()
    if not rows:
        if not create:
            return False
        for _, sql in DDL.values():
            cx.execute(sql)
        return True
    expected = {name: (kind, " ".join(sql.split())) for name, (kind, sql) in DDL.items()}
    expected.update((f"sqlite_autoindex_{TABLE}_{n}", ("index", None)) for n in (1, 2, 3))
    actual = {r["name"]: (r["type"], " ".join(r["sql"].split()) if r["sql"] is not None else None) for r in rows}
    if actual != expected or len(rows) != len(expected):
        raise unknown()
    return True


class OfflineRenderRecovery:
    def __init__(self, api):
        self.store, self.admission, self.guard = api.store, api.admission, api.offline_recovery_guard
        self.scope = self.store.scope.to_dict()
        if (not api.offline_recovery_enabled or self.scope["account_id"] != "owner"
                or not callable(self.admission) or not callable(self.guard)):
            raise unavailable()

    def _saved(self, cx, run_id):
        run = cx.execute("SELECT id,revision_id,state,cancel_requested,public_error FROM v3_runs WHERE id=?",
                         (run_id,)).fetchone()
        if run is None or not self.store._compiler_visible(self.store._saved_compiler(cx, run_id)):
            raise unavailable()
        try:
            revision = self.store._read_revision(cx, run_id)
        except Conflict:
            raise held() from None
        if revision.revision_id != run["revision_id"] or revision.scope != self.store.scope:
            raise held()
        return run, revision

    def _incarnation(self, cx, run, revision):
        rid = run["id"]
        error = run["public_error"]
        code, separator, _ = error.partition(":") if type(error) is str else ("", "", "")
        if (revision.compiler_version != COMPILER_VERSION or run["state"] != "hold" or run["cancel_requested"]
                or not separator or code not in RETRYABLE_RENDER_FAILURES
                or self.store._resume_hold(cx, rid, run["state"], revision.compiler_version,
                                           lambda: self.store._plan_barrier(cx, rid))
                or self.store._offline_recovery_financial_hold(cx, rid)):
            raise held()
        try:
            rows = self.store._verified_graph_rows(cx, rid)
        except Conflict:
            raise held() from None
        failed = [r for r in rows if r["state"] == "failed"]
        if (len(failed) != 1 or failed[0]["kind"] != "render" or failed[0]["reason"] != run["public_error"]
                or any(r["state"] not in {"pending", "done", "failed"} for r in rows)):
            raise held()
        failed_node, = failed
        count, disallowed = cx.execute("SELECT count(*), COALESCE(SUM(CASE WHEN transport!='local' "
            "OR receipt IS NOT NULL OR revision_id!=? OR state NOT IN ('completed','failed','interrupted') "
            "THEN 1 ELSE 0 END),0) FROM v3_attempts WHERE run_id=?", (revision.revision_id, rid)).fetchone()
        attempts = cx.execute("SELECT * FROM v3_attempts WHERE run_id=? AND node_id=? ORDER BY rowid",
                              (rid, failed_node["node_id"])).fetchall()
        tail = cx.execute("SELECT max(id) FROM v3_events WHERE run_id=?", (rid,)).fetchone()[0]
        # The worker records ATTEMPT_LIMIT_REACHED only on a later claim.
        # Do not offer or queue a command that cannot start another local try.
        if disallowed or type(tail) is not int or tail <= 0 or not 0 < len(attempts) < MAX_LOCAL_ATTEMPTS:
            raise held()
        current = attempts[-1]
        token = failed_node["claim_token"]
        if (type(token) is not str or re.fullmatch(r"[a-f0-9]{32}", token) is None
                or current["claim_token"] != token or current["state"] != "failed"
                or current["transport"] != "local" or current["receipt"] is not None
                or current["revision_id"] != revision.revision_id or current["asset_revision_id"] is not None
                or sum(attempt["claim_token"] == token for attempt in attempts) != 1):
            raise held()
        try:
            expected_request = self.store._materialize(cx, run, failed_node, rows)
        except (Conflict, ValueError, TypeError, KeyError, StopIteration, RecursionError):
            raise held() from None
        if (current["request_json"] != canonical(expected_request)
                or current["request_digest"] != digest_json(expected_request)):
            raise held()
        claims, last_claim = cx.execute("SELECT count(*),max(id) FROM v3_events "
            "WHERE run_id=? AND node_id=? AND kind='local_claim'", (rid, failed_node["node_id"])).fetchone()
        if claims != len(attempts) or claims != failed_node["generation"] or type(last_claim) is not int:
            raise held()
        causal = cx.execute("SELECT id,kind,detail FROM v3_events WHERE run_id=? AND node_id=? "
                            "AND id>? ORDER BY id LIMIT 2", (rid, failed_node["node_id"], last_claim)).fetchall()
        if len(causal) != 1 or causal[0]["kind"] != "failed" or causal[0]["detail"] != failed_node["reason"]:
            raise held()
        basis = {"schema_version": INTENT, "scope": self.scope, "run_id": rid,
                 "execution_digest": revision.digest, "last_run_event": tail,
                 "attempt_count": count, "render_attempt_id": current["id"],
                 "render_attempt_digest": current["request_digest"], "render_claim_event": last_claim,
                 "render_failure_event": causal[0]["id"],
                 "nodes": [[n["node_id"], n["state"], n["generation"], n["asset_revision_id"]] for n in rows]}
        # Keep existing disk-hold command identities interoperable across
        # upgrades and bind the new timeout incarnation to its distinct code.
        if code == "MEDIA_TIMEOUT":
            basis["render_failure_code"] = code
        return digest_json(basis)

    def intent(self, run_id):
        with self.store.tx(False) as cx:
            row, revision = self._saved(cx, run_id)
            return {"api_version": API_VERSION, "schema_version": INTENT, "intent": ACTION,
                    "scope": self.scope, "run_id": run_id, "execution_digest": revision.digest,
                    "incarnation": self._incarnation(cx, row, revision), "may_start_paid_work": False}

    def _command_sha(self, run_id, data):
        return digest_json({"scope": self.scope, "run_id": run_id, "command": data})

    @staticmethod
    def _validate(data):
        fields(data, {"api_version", "intent_version", "intent", "request_id",
                      "execution_digest", "incarnation", "confirmed_offline"})
        if (data["api_version"] != API_VERSION or data["intent_version"] != INTENT or data["intent"] != ACTION
                or data["confirmed_offline"] is not True or not matches(REQUEST, data["request_id"])
                or not matches(SHA, data["execution_digest"]) or not matches(SHA, data["incarnation"])):
            raise APIError(400, "REQUEST_FIELDS", "Confirm the exact checked local render command.")

    def _binding(self, run_id, request_id, digest, incarnation, command_sha, event):
        # Ordinary history may show this opaque digest, never command bytes.
        return digest_json({"schema_version": COMMAND, "scope": self.scope, "run_id": run_id,
                            "request_id": request_id, "execution_digest": digest, "incarnation": incarnation,
                            "command_sha256": command_sha, "resume_event": event})

    def _document(self, run_id, request_id, digest, incarnation, command_sha, event, binding):
        return {"api_version": API_VERSION, "schema_version": COMMAND, "scope": self.scope,
                "run_id": run_id, "request_id": request_id, "execution_digest": digest,
                "incarnation": incarnation, "command_sha256": command_sha, "resume_event": event,
                "binding_event": binding, "outcome": "local_transition_committed",
                "provider_dispatch_authorized": False}

    def _receipt(self, cx, run_id, request_id):
        if not layout(cx):
            return None
        row = cx.execute(f"SELECT * FROM {TABLE} WHERE request_id=? AND run_id=?", (request_id, run_id)).fetchone()
        if row is None:
            return None
        try:
            data, value = json.loads(row["command_body"]), json.loads(row["body"])
            self._validate(data)
            digest, incarnation = data["execution_digest"], data["incarnation"]
            event, binding = value["resume_event"], value["binding_event"]
            if type(event) is not int or event < 1 or type(binding) is not int or binding != event + 1:
                raise unknown()
            command_sha = self._command_sha(run_id, data)
            expected = self._document(run_id, request_id, digest, incarnation, command_sha, event, binding)
            if (data["request_id"] != request_id or incarnation != row["incarnation"]
                    or canonical(data) != row["command_body"] or command_sha != row["command_sha"]
                    or binding != row["binding_event"] or canonical(expected) != row["body"]
                    or digest_json(expected) != row["body_sha"]):
                raise unknown()
            events = cx.execute("SELECT id,kind,node_id,detail FROM v3_events WHERE run_id=? AND id IN (?,?) ORDER BY id",
                                (run_id, event, binding)).fetchall()
            if (len(events) != 2 or events[0]["kind"] != "resume" or events[0]["node_id"] is not None
                    or events[1]["kind"] != BINDING_EVENT or events[1]["node_id"] is not None
                    or events[1]["detail"] != self._binding(run_id, request_id, digest, incarnation, command_sha, event)):
                raise unknown()
        except (APIError, KeyError, TypeError, ValueError, RecursionError):
            raise unknown() from None
        return expected

    def outcome(self, run_id, request_id):
        if not matches(REQUEST, request_id):
            raise unavailable()
        with self.store.tx(False) as cx:
            _, revision = self._saved(cx, run_id)
            value = self._receipt(cx, run_id, request_id)
            if value is not None:
                if value["execution_digest"] != revision.digest:
                    raise unknown()
                return value
            return {"api_version": API_VERSION, "schema_version": COMMAND, "scope": self.scope,
                    "run_id": run_id, "request_id": request_id, "outcome": "unknown",
                    "provider_dispatch_authorized": False}

    def _preflight(self, cx, run_id, data, command_sha):
        request_id = data["request_id"]
        row, revision = self._saved(cx, run_id)
        prior = self._receipt(cx, run_id, request_id)
        if prior is not None:
            if prior["command_sha256"] != command_sha or prior["execution_digest"] != revision.digest:
                raise stale()
            return prior, revision
        if layout(cx) and cx.execute(f"SELECT 1 FROM {TABLE} WHERE request_id=? OR (run_id=? AND incarnation=?)",
                                     (request_id, run_id, data["incarnation"])).fetchone():
            raise stale()
        if revision.digest != data["execution_digest"] or self._incarnation(cx, row, revision) != data["incarnation"]:
            raise stale()
        return None, revision

    def submit(self, run_id, data):
        self._validate(data)
        request_id = data["request_id"]
        command_sha = self._command_sha(run_id, data)
        try:
            with self.guard():
                with self.store.tx(False) as cx:
                    prior, revision = self._preflight(cx, run_id, data, command_sha)
                if prior is not None:
                    return 200, prior
                # Do not hold a workspace transaction across capacity refresh.
                with self.admission(request_id, revision.digest, new_run=False, run_id=run_id) as ticket:
                    with self.store.tx() as cx:
                        prior, locked = self._preflight(cx, run_id, data, command_sha)
                        if prior is not None:
                            raise unknown()
                        layout(cx, create=True)
                        self.store._queue_local_resume(cx, run_id)
                        event = cx.execute("SELECT last_insert_rowid()").fetchone()[0]
                        detail = self._binding(run_id, request_id, locked.digest, data["incarnation"], command_sha, event)
                        self.store._event(cx, run_id, BINDING_EVENT, detail)
                        binding = cx.execute("SELECT last_insert_rowid()").fetchone()[0]
                        if binding != event + 1:
                            raise unknown()
                        value = self._document(run_id, request_id, locked.digest, data["incarnation"], command_sha,
                                               event, binding)
                        cx.execute(f"INSERT INTO {TABLE} VALUES (?,?,?,?,?,?,?,?)", (
                            request_id, run_id, data["incarnation"], command_sha, canonical(data), binding,
                            canonical(value), digest_json(value)))
                    # Existing pending bound slot is conservative if this ACK
                    # fails; the independent receipt proves the graph result.
                    ticket.confirm(run_id=run_id, active=True)
                return 201, value
        except AuthorityUnavailable:
            raise unknown() from None
        except Conflict:
            raise held() from None
        except (OSError, sqlite3.Error):
            raise unknown() from None

"""The database is the queue and the authorization ledger for a single studio."""
from contextlib import contextmanager, nullcontext
from pathlib import Path
import json
import re
import sqlite3
import uuid

ROOT = Path(__file__).resolve().parent
VOICES = ("Kore", "Aoede", "Puck", "Charon", "Fenrir", "Leda", "Orus", "Zephyr")
MIN_CAP = 400
DAILY_CAP = 2000
MONTHLY_CAP = 18000
RETIRED_PROVIDER = "This run used a retired video provider. Saved files and charges were kept; it will not be repurchased automatically."
SCRIPT_BILLING_REJECTION = "Gemini billing or prepaid credits prevented the request"
SCRIPT_BILLING_REASON = f"HTTP 402: {SCRIPT_BILLING_REJECTION}."
SCRIPT_TOKEN_LIMIT = "Gemini did not complete generation (MAX_TOKENS)."
SCRIPT_JSON_FAILURE = "Gemini responded, but the script was not valid structured JSON."
SCRIPT_CONTINUITY_FAILURE = "Gemini responded, but its script did not meet the four-beat visual continuity contract."
# Match the exact persisted reasons, including from older running releases.
# Safety/policy refusals, arbitrary provider errors and lost responses stay blocked.
SCRIPT_FIELD_FAILURES = {
    "shape": "Gemini returned a storyboard with missing or unexpected fields.",
    "subject": "Gemini returned an unusable storyboard subject anchor.",
    "world": "Gemini returned an unusable storyboard setting anchor.",
    "style": "Gemini returned an unusable storyboard style anchor.",
    "narration": "Gemini returned a missing or invalid narration line.",
    "action": "Gemini returned a missing or invalid storyboard action.",
    "end_state": "Gemini returned a missing or invalid final-frame description.",
    "progression": "Gemini repeated the same narration or action across all four beats.",
}
SCRIPT_OUTPUT_RETRY_REASONS = (
    SCRIPT_TOKEN_LIMIT, SCRIPT_JSON_FAILURE, SCRIPT_CONTINUITY_FAILURE, *SCRIPT_FIELD_FAILURES.values()
)
SCRIPT_REASON_PARAMS = ",".join("?" for _ in (SCRIPT_BILLING_REASON, *SCRIPT_OUTPUT_RETRY_REASONS))


def replacement_kind(step):
    if step["name"] == "script":
        return "script_billing" if step["reason"] == SCRIPT_BILLING_REASON else "script_output"
    return None

NARRATION_FORMAT_FAILURE = "Gemini responded, but the narration audio was invalid or unsupported."



def storyboard(manifest, *, expected_beats=4):
    """Allowlist timing and editorial text, never pass through a whole manifest."""
    try:
        shots = json.loads(manifest or "[]")
    except (TypeError,ValueError):
        return []
    if not isinstance(shots,list) or not 1 <= len(shots) <= expected_beats:
        return []
    output, frames = [], 0
    for index,shot in enumerate(shots,1):
        if not isinstance(shot,dict) or type(shot.get("beat")) is not int or shot["beat"] != index:
            return []
        n, text, prompt = shot.get("frames"), shot.get("text"), shot.get("prompt")
        if type(n) is not int or not 0 < n <= 450 or not isinstance(text,str) or not text.strip() or len(text)>500:
            return []
        action = ""
        if isinstance(prompt,str) and prompt.startswith("Subject: "):
            action = prompt.partition(" | Action: ")[2].partition(" | End state: ")[0].strip()
            if len(action)>220:
                action = ""
        output.append({"beat":index,"start":frames/30,"end":(frames+n)/30,
                       "narration":text,"action":action})
        frames += n
    return output


class Conflict(Exception):
    """An action cannot change state under its current preconditions."""


class Store:
    def __init__(self, root, *, allow_legacy_key=True, require_existing=False):
        self.allow_legacy_key=allow_legacy_key
        self.account_budget=None
        self.root = Path(root).resolve()
        if not require_existing:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = self.root / "studio.sqlite3"
        self._allow_create = not require_existing
        with self.tx(write=False) as cx:
            self._allow_create = False
            if require_existing:
                tables={row[0] for row in cx.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('runs','workspace_settings')"
                )}
                if tables != {"runs","workspace_settings"}:
                    raise Conflict("The saved workspace database needs to be restored.")
                try:
                    cx.execute("SELECT ceiling,created,disposition FROM all_exposure LIMIT 0")
                except sqlite3.Error:
                    raise Conflict("The saved spending history needs to be restored.") from None
            cx.execute("PRAGMA journal_mode=WAL")
            cx.executescript((ROOT / "schema.sql").read_text())
        with self.tx() as cx:
            columns={row["name"] for row in cx.execute("PRAGMA table_info(workspace_settings)")}
            for col in ("audience","language","tone","guardrails"):
                if col not in columns:
                    cx.execute(f"ALTER TABLE workspace_settings ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            run_columns={row["name"] for row in cx.execute("PRAGMA table_info(runs)")}
            for col in ("provider_key_version","provider_models","creative_context"):
                if col not in run_columns:
                    cx.execute(f"ALTER TABLE runs ADD COLUMN {col} TEXT")
            if "duration_plan" not in run_columns:
                cx.execute("ALTER TABLE runs ADD COLUMN duration_plan TEXT")
            if "duration_claim" not in run_columns:
                cx.execute("ALTER TABLE runs ADD COLUMN duration_claim INTEGER NOT NULL DEFAULT 0")
            # Old images leave the durable claim counter unchanged. Block their
            # claim before any provider I/O; legacy rows remain compatible.
            cx.execute("""CREATE TRIGGER IF NOT EXISTS duration_plan_worker_contract
                BEFORE UPDATE OF state ON runs
                WHEN NEW.duration_plan IS NOT NULL AND NEW.state='running' AND OLD.state!='running'
                     AND NEW.duration_claim != OLD.duration_claim + 1
                BEGIN SELECT RAISE(ABORT, 'Duration-aware worker required'); END""")
            cx.execute("CREATE TABLE IF NOT EXISTS workspace_genre ("
                       "singleton INTEGER PRIMARY KEY CHECK(singleton=1), genre TEXT NOT NULL)")
            cx.execute("CREATE TABLE IF NOT EXISTS suggestion_ledger_version "
                       "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL)")
            known=cx.execute("SELECT version FROM suggestion_ledger_version WHERE singleton=1").fetchone()
            if known:
                try:
                    cx.execute("SELECT ceiling,created,disposition FROM account_suggestion_spend LIMIT 0")
                except sqlite3.Error:
                    raise Conflict("The saved Gemini suggestion ledger needs to be restored.") from None
            cx.execute("""CREATE TABLE IF NOT EXISTS account_suggestion_spend (
                id TEXT PRIMARY KEY,
                ceiling INTEGER NOT NULL CHECK(ceiling>0),
                created INTEGER NOT NULL DEFAULT (unixepoch()),
                disposition TEXT NOT NULL CHECK(disposition IN ('reserved','exposure'))
            )""")
            cx.execute("INSERT OR IGNORE INTO suggestion_ledger_version VALUES (1,1)")
            from .provider_settings import install
            install(cx)

    @contextmanager
    def tx(self, write=True):
        if self.db.is_symlink():
            raise Conflict("The saved workspace database needs to be restored.")
        mode = "rwc" if self._allow_create else "rw"
        try:
            cx = sqlite3.connect(self.db.as_uri()+"?mode="+mode, uri=True, isolation_level=None, timeout=10)
        except sqlite3.OperationalError:
            raise Conflict("The saved workspace database is unavailable. Restore it before continuing.") from None
        cx.row_factory = sqlite3.Row
        try:
            cx.execute("PRAGMA foreign_keys=ON")
            cx.execute("PRAGMA synchronous=FULL")
            if write:
                cx.execute("BEGIN IMMEDIATE")
            yield cx
            cx.commit()
        except BaseException:
            cx.rollback()
            raise
        finally:
            cx.close()

    def workspace(self):
        with self.tx(False) as cx:
            row = cx.execute("SELECT name,brief,voice,cap,audience,language,tone,guardrails,"
                             "coalesce((SELECT genre FROM workspace_genre WHERE singleton=1),'') AS genre "
                             "FROM workspace_settings WHERE singleton=1").fetchone()
        return dict(row) if row else {"name":"ReelFurnace","brief":"","voice":"Kore","cap":550,
                                      "audience":"","language":"","tone":"","guardrails":"","genre":""}

    def save_workspace(self, data):
        name, brief, voice, cap = (data.get(k) for k in ("name","brief","voice","cap"))
        if not isinstance(name,str) or not 1<=len(name.strip())<=80:
            raise ValueError("Enter a workspace name of up to 80 characters.")
        if not isinstance(brief,str) or len(brief.strip())>750:
            raise ValueError("Use up to 750 characters for the default creative brief.")
        if voice not in VOICES:
            raise ValueError("Choose a supported default narrator.")
        if type(cap) is not int or not MIN_CAP<=cap<=10000:
            raise ValueError("Set a default budget between $4 and $100.")
        fields=[]
        for k,max_length in (("audience",180),("language",40),("tone",120),("guardrails",350)):
            v=data.get(k,"")
            if not isinstance(v,str) or len(v.strip())>max_length:
                raise ValueError(f"Enter up to {max_length} characters for {k}.")
            fields.append(v.strip())
        genre=data.get("genre","")
        if not isinstance(genre,str) or len(genre.strip())>100:
            raise ValueError("Enter up to 100 characters for the genre.")
        with self.tx() as cx:
            cx.execute("INSERT INTO workspace_settings VALUES (1,?,?,?,?,?,?,?,?) "
                       "ON CONFLICT(singleton) DO UPDATE SET name=excluded.name,brief=excluded.brief,"
                       "voice=excluded.voice,cap=excluded.cap,audience=excluded.audience,"
                       "language=excluded.language,tone=excluded.tone,guardrails=excluded.guardrails",
                       (name.strip(),brief.strip(),voice,cap,*fields))
            if "genre" in data:
                cx.execute("INSERT INTO workspace_genre VALUES (1,?) ON CONFLICT(singleton) "
                           "DO UPDATE SET genre=excluded.genre",(genre.strip(),))

    def create(self, topic, voice, mode, cap, request_id=None, *, pin_provider=False,
               account=None, allow_legacy_key=None, allow_new=True, minimum_seconds=None, allow_duration=False):
        if not isinstance(topic, str) or not 4 <= len(topic.strip()) <= 750:
            raise ValueError("Enter a brief between 4 and 750 characters.")
        if voice not in VOICES or mode not in ("fixture", "live"):
            raise ValueError("Choose a supported voice and generation mode.")
        if type(cap) is not int or not (MIN_CAP <= cap <= 10000 if mode == "live" else cap == 0):
            raise ValueError("Live generation requires an approved cap between $4 and $100.")
        if request_id is not None and (not isinstance(request_id,str) or not re.fullmatch(r"[0-9a-f-]{36}",request_id)):
            raise ValueError("Invalid submission identifier.")
        if minimum_seconds is not None and (type(minimum_seconds) is not int or minimum_seconds < 1):
            raise ValueError("Enter a minimum duration in whole seconds.")
        values = (topic.strip(), voice, mode, cap)
        rid = str(uuid.uuid4())
        inherited_key = None
        if mode=="live" and pin_provider and account is not None:
            # Only this root or one of its workspace databases can inherit its account default.
            if self.root != account.root and self.root.parent != account.root/"owner-workspaces":
                raise Conflict("This workspace does not belong to the active account.")
            if self.root != account.root:
                # Take one immutable snapshot before the workspace write transaction. No account
                # connection remains open while the workspace write lock is held.
                from .provider_settings import account_key_snapshot
                with account.tx(False) as account_cx:
                    inherited_key = account_key_snapshot(account_cx)
        guard = self._budget_guard() if minimum_seconds is not None else nullcontext()
        with guard, self.tx() as cx:
            if request_id is not None:
                previous = cx.execute("SELECT r.id,r.topic,r.voice,r.mode,r.cap,r.duration_plan FROM submissions s "
                                      "JOIN runs r ON r.id=s.run_id WHERE s.request_id=?", (request_id,)).fetchone()
                if previous:
                    from .duration import load_plan
                    old_minimum = load_plan(previous["duration_plan"]).minimum_seconds if previous["duration_plan"] else None
                    if tuple(previous)[1:5] != values or old_minimum != minimum_seconds:
                        raise Conflict("That submission identifier was used for different settings.")
                    return previous["id"]
            if not allow_new:
                raise Conflict("Live mode requires configured providers and explicit authorization.")
            duration_json = None
            if minimum_seconds is not None:
                if not allow_duration or mode!="live":
                    raise ValueError("A minimum duration is not enabled for new live runs here.")
                from .duration import plan_duration
                from .provider_settings import TEXT_CEILING, VOICE_CEILING, VIDEO_CENTS_PER_SECOND
                plan = plan_duration(minimum_seconds,min(cap, DAILY_CAP, MONTHLY_CAP),
                                     script_cents=TEXT_CEILING, voice_cents=VOICE_CEILING,
                                     video_cents_per_second=VIDEO_CENTS_PER_SECOND)
                try:
                    self.check_account_budget(cx, plan.minimum_exposure_cents)
                except Conflict as error:
                    # A definitive pre-insert rejection lets Create correct its input.
                    raise ValueError(str(error)) from None
                duration_json = json.dumps(plan.snapshot())
            key_version, models = None, None
            if mode=="live" and pin_provider:
                from .provider_settings import account_key_snapshot, pin_for_run
                if account is not None and self.root == account.root:
                    inherited_key = account_key_snapshot(cx)
                key_version, models = pin_for_run(cx, inherited_key=inherited_key,
                    allow_legacy=self.allow_legacy_key and allow_legacy_key is not False)
            style=cx.execute("SELECT audience,language,tone,guardrails,"
                             "coalesce((SELECT genre FROM workspace_genre WHERE singleton=1),'') AS genre "
                             "FROM workspace_settings WHERE singleton=1").fetchone()
            creative_context=json.dumps({k:v for k,v in dict(style).items() if v and k!="language"}) if style else None
            cx.execute("INSERT INTO runs(id,state,topic,voice,mode,cap,provider_key_version,provider_models,creative_context,duration_plan) "
                       "VALUES (?,'queued',?,?,?,?,?,?,?,?)",(rid,*values,key_version,models,creative_context,duration_json))
            if request_id is not None:
                cx.execute("INSERT INTO submissions VALUES (?,?)", (request_id,rid))
            self.event(cx, rid, "queue", "Short queued")
        return rid

    def event(self, cx, rid, stage, message):
        cx.execute("INSERT INTO events(run_id,stage,message) VALUES (?,?,?)", (rid,stage,message))

    def view(self, rid):
        with self.tx(False) as cx:
            row = cx.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            if not row:
                return None
            data = dict(row)
            count = 4
            if data.get("duration_plan"):
                from .duration import load_plan
                try:
                    duration = load_plan(data["duration_plan"])
                    count = duration.beats
                    data["minimum_duration_seconds"] = duration.minimum_seconds
                except ValueError:
                    count = 0
            if data["state"] in ("review","approved"):
                data["storyboard"] = storyboard(data.get("manifest"), expected_beats=count)
            for private in ("manifest","provider_key_version","provider_models","creative_context","duration_plan","duration_claim"):
                data.pop(private,None)
            data["steps"] = [dict(x) for x in cx.execute(
                "SELECT name,state,ceiling,reason FROM steps WHERE run_id=? ORDER BY ordinal", (rid,))]
            data["retired_provider"] = self.retired_video(cx,rid)
            if data["retired_provider"] and data["state"]=="hold":
                data["public_error"] = RETIRED_PROVIDER
            candidate=None if data["retired_provider"] else self.rejected_for_replacement(cx,rid)
            if data["state"]=="hold" and candidate is not None:
                data["replacement"]={"name":candidate["name"],"ceiling":candidate["ceiling"]}
                kind = replacement_kind(candidate)
                if kind:
                    data["replacement"]["kind"] = kind
            data["events"] = [dict(x) for x in cx.execute(
                "SELECT stage,message,created FROM events WHERE run_id=? ORDER BY id DESC LIMIT 25", (rid,))]
            data["exposure"] = cx.execute(
                "SELECT coalesce(sum(ceiling),0) FROM all_exposure WHERE run_id=?", (rid,)).fetchone()[0]
            return data

    def list(self, *, finished=False):
        with self.tx(False) as cx:
            return [dict(x) for x in cx.execute(
                "SELECT id,topic,state,mode,created FROM runs"
                + (" WHERE state IN ('review','approved')" if finished else "")
                + " ORDER BY created DESC,rowid DESC LIMIT 30")]

    def step(self, rid, name, ordinal, provider, ceiling):
        with self.tx() as cx:
            cx.execute("INSERT OR IGNORE INTO steps(run_id,name,ordinal,state,provider,ceiling) "
                       "VALUES (?,?,?,'ready',?,?)", (rid,name,ordinal,provider,ceiling))
            return dict(cx.execute("SELECT * FROM steps WHERE run_id=? AND name=?", (rid,name)).fetchone())

    def _budget_guard(self):
        return self.account_budget.guard() if self.account_budget is not None else nullcontext()

    def dispatch(self, rid, name):
        with self._budget_guard(), self.tx() as cx:
            run = cx.execute("SELECT state,cap FROM runs WHERE id=?", (rid,)).fetchone()
            step = cx.execute("SELECT state,ceiling FROM steps WHERE run_id=? AND name=?", (rid,name)).fetchone()
            if run["state"] != "running" or step["state"] != "ready":
                raise Conflict("Already started or not eligible to dispatch.")
            estimate = step["ceiling"]
            if estimate:
                self.check_budget(cx, rid, run["cap"], estimate)
                cx.execute("INSERT INTO budget_records(run_id,step,ceiling,disposition) VALUES (?,?,?,'reserved')",
                           (rid,name,estimate))
            cx.execute("UPDATE steps SET state='dispatching' WHERE run_id=? AND name=?", (rid,name))
            self.event(cx,rid,name,"Submission recorded before contacting provider")

    def check_budget(self, cx, rid, cap, estimate):
        total = cx.execute("SELECT coalesce(sum(ceiling),0) FROM all_exposure WHERE run_id=?", (rid,)).fetchone()[0]
        if total + estimate > cap:
            raise Conflict("Not authorized: this step exceeds the run spending limit.")
        self.check_account_budget(cx, estimate)

    def check_account_budget(self, cx, estimate):
        for start, limit, label in (("date('now')",DAILY_CAP,"UTC day"),
                                    ("date('now','start of month')",MONTHLY_CAP,"UTC month")):
            window=cx.execute("SELECT unixepoch("+start+")").fetchone()[0]
            total=cx.execute("SELECT coalesce(sum(ceiling),0) FROM all_exposure "
                             "WHERE created>=? OR disposition='reserved'",(window,)).fetchone()[0]
            if self.account_budget is not None:
                total+=self.account_budget.other_exposure(self.db,cx,window)
                total+=self.account_budget.suggestion_exposure(self.db,cx,window)
            else:
                total+=cx.execute("SELECT coalesce(sum(ceiling),0) FROM account_suggestion_spend "
                                  "WHERE created>=? OR disposition='reserved'",(window,)).fetchone()[0]
            if total + estimate > limit:
                raise Conflict(f"Not authorized: this step exceeds the {label} spending limit.")

    def reserve_topic_suggestion(self, estimate):
        """Durably reserve the bounded text request before contacting Gemini."""
        if self.account_budget is not None and self.root != self.account_budget.root:
            raise Conflict("Topic suggestions require the account’s budget store.")
        if type(estimate) is not int or estimate <= 0:
            raise ValueError("A positive suggestion estimate is required.")
        attempt=str(uuid.uuid4())
        with self._budget_guard(), self.tx() as cx:
            self.check_account_budget(cx,estimate)
            cx.execute("INSERT INTO account_suggestion_spend(id,ceiling,disposition) VALUES (?,?,'reserved')",
                       (attempt,estimate))
        return attempt

    def settle_topic_suggestion(self, attempt):
        with self._budget_guard(), self.tx() as cx:
            count=cx.execute("UPDATE account_suggestion_spend SET disposition='exposure' "
                             "WHERE id=? AND disposition='reserved'",(attempt,)).rowcount
            if count!=1:
                raise Conflict("The Gemini suggestion’s spending record is unavailable.")

    @staticmethod
    def retired_video(cx, rid):
        return cx.execute(
            "SELECT 1 FROM steps WHERE run_id=? AND name GLOB 'shot *' "
            "AND provider IS NOT NULL AND provider!='gemini_omni' AND state!='done'", (rid,)
        ).fetchone() is not None or cx.execute(
            "SELECT 1 FROM steps WHERE run_id=? AND name GLOB 'shot *' "
            "AND provider IS NOT NULL AND provider!='gemini_omni' GROUP BY run_id HAVING count(*)<4", (rid,)
        ).fetchone() is not None

    @staticmethod
    def rejected_for_replacement(cx, rid):
        return cx.execute("SELECT s.name,s.request_id,s.provider,s.reason,b.ceiling,b.created FROM steps s "
                          "JOIN budget_records b ON b.run_id=s.run_id AND b.step=s.name "
                          "WHERE s.run_id=? AND s.state='rejected' AND b.disposition='exposure' AND "
                          "((s.provider='gemini_omni' AND s.request_id IS NOT NULL) OR "
                          "(s.provider='gemini' AND s.name='narration ' || s.ordinal AND s.ordinal>=1 "
                          "AND s.reason=? AND s.artifact IS NULL AND NOT EXISTS (SELECT 1 FROM replaced_narration_attempts a "
                          "WHERE a.run_id=s.run_id AND a.step=s.name)) OR "
                          f"(s.provider='gemini' AND s.name='script' AND s.reason IN ({SCRIPT_REASON_PARAMS}) AND s.request_id IS NULL "
                          "AND s.artifact IS NULL AND NOT EXISTS (SELECT 1 FROM replaced_script_attempts a "
                          "WHERE a.run_id=s.run_id AND a.step=s.name))) ORDER BY s.ordinal LIMIT 1",
                          (rid,NARRATION_FORMAT_FAILURE,SCRIPT_BILLING_REASON,*SCRIPT_OUTPUT_RETRY_REASONS)).fetchone()

    def replace_rejected(self,rid,ceiling,*,kind=None):
        if type(ceiling) is not int:
            raise ValueError("Confirm the quoted replacement amount.")
        with self._budget_guard(), self.tx() as cx:
            run = cx.execute("SELECT state,cap,manifest FROM runs WHERE id=?", (rid,)).fetchone()
            if not run or run["state"]!="hold":
                raise Conflict("Only a held run can replace a failed step.")
            if self.retired_video(cx,rid):
                raise Conflict(RETIRED_PROVIDER)
            if cx.execute("SELECT 1 FROM steps WHERE run_id=? AND state IN ('uncertain','dispatching','accepted')",
                          (rid,)).fetchone():
                raise Conflict("Reconcile the outstanding provider request before buying a replacement.")
            old = self.rejected_for_replacement(cx,rid)
            if not old or old["ceiling"]!=ceiling:
                raise Conflict("There is no failed step matching this replacement quote.")
            expected_kind = replacement_kind(old)
            if kind != expected_kind:
                raise Conflict("This replacement quote changed. Refresh the run before confirming.")
            completed = {x[0] for x in cx.execute("SELECT name FROM steps WHERE run_id=? AND state='done'",(rid,))}
            remaining = sum(s["ceiling"] for s in json.loads(run["manifest"] or "[]")
                            if f"shot {s['beat']}" not in completed)
            self.check_budget(cx,rid,run["cap"],max(ceiling,remaining) if old["provider"]=="gemini_omni" else ceiling+remaining)
            if old["provider"]=="gemini_omni":
                cx.execute("INSERT INTO replaced_attempts(run_id,step,request_id,ceiling,created) VALUES (?,?,?,?,?)",
                           (rid,old["name"],old["request_id"],old["ceiling"],old["created"]))
            elif old["name"]=="script":
                cx.execute("INSERT INTO replaced_script_attempts(run_id,step,reason,ceiling,created) VALUES (?,?,?,?,?)",
                           (rid,old["name"],old["reason"],old["ceiling"],old["created"]))
            else:
                cx.execute("INSERT INTO replaced_narration_attempts(run_id,step,reason,ceiling,created) VALUES (?,?,?,?,?)",
                           (rid,old["name"],old["reason"],old["ceiling"],old["created"]))
            cx.execute("DELETE FROM budget_records WHERE run_id=? AND step=?", (rid,old["name"]))
            cx.execute("UPDATE steps SET state='ready',request_id=NULL,reason=NULL WHERE run_id=? AND name=?",
                       (rid,old["name"]))
            cx.execute("UPDATE runs SET state='queued',public_error=NULL,updated=unixepoch() WHERE id=?", (rid,))
            self.event(cx,rid,old["name"],"Owner authorized a replacement; prior budget exposure was kept")

    def transition(self, rid, name, state, *, receipt=None, artifact=None, reason=None):
        allowed = {
            "done": ("ready","dispatching","accepted","uncertain","retryable"),
            "accepted": ("dispatching",),
            "uncertain": ("dispatching",),
            "rejected": ("accepted","dispatching"),
            "retryable": ("ready","retryable"),
        }
        previous = allowed[state]
        with self.tx() as cx:
            mark = ",".join("?" for _ in previous)
            changed = cx.execute(f"UPDATE steps SET state=?,request_id=coalesce(?,request_id),artifact=?,reason=? "
                                 f"WHERE run_id=? AND name=? AND state IN ({mark})",
                                 (state,receipt,artifact,reason,rid,name,*previous)).rowcount
            if changed != 1:
                raise Conflict("Stage state changed.")
            if state in ("done","rejected"):
                cx.execute("UPDATE budget_records SET disposition='exposure' WHERE run_id=? AND step=?", (rid,name))
            self.event(cx,rid,name,reason or {"done":"Output saved","accepted":"Provider accepted the request"}.get(state,state))

    def hold(self, rid, reason):
        with self.tx() as cx:
            cx.execute("UPDATE runs SET state='hold',public_error=?,updated=unixepoch() WHERE id=? AND state='running'", (reason,rid))
            self.event(cx,rid,"hold",reason)

    def resume(self, rid):
        with self.tx() as cx:
            run = cx.execute("SELECT state FROM runs WHERE id=?", (rid,)).fetchone()
            if not run or run["state"] != "hold":
                raise Conflict("Only a held run can be resumed.")
            if self.retired_video(cx,rid):
                raise Conflict(RETIRED_PROVIDER)
            if cx.execute("SELECT 1 FROM steps WHERE run_id=? AND state IN ('uncertain','rejected','dispatching')", (rid,)).fetchone():
                raise Conflict("This run needs provider reconciliation. Resume will not buy a replacement.")
            cx.execute("UPDATE runs SET state='queued',public_error=NULL,updated=unixepoch() WHERE id=?", (rid,))
            self.event(cx,rid,"queue","Resume requested; saved steps will be reused")




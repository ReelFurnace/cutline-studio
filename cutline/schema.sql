PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS runs (
 id TEXT PRIMARY KEY,
 state TEXT NOT NULL CHECK(state IN ('queued','running','hold','review','approved')),
 topic TEXT NOT NULL,
 voice TEXT NOT NULL,
 mode TEXT NOT NULL CHECK(mode IN ('fixture','live')),
 recovery_only INTEGER NOT NULL DEFAULT 0 CHECK(recovery_only IN (0,1)),
 cap INTEGER NOT NULL CHECK(cap BETWEEN 0 AND 10000),
 manifest TEXT,
 public_error TEXT,
 created INTEGER NOT NULL DEFAULT (unixepoch()),
 updated INTEGER NOT NULL DEFAULT (unixepoch())
);

CREATE TABLE IF NOT EXISTS steps (
 run_id TEXT NOT NULL REFERENCES runs(id),
 name TEXT NOT NULL,
 ordinal INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('ready','dispatching','accepted','done','uncertain','retryable','rejected')),
 provider TEXT,
 request_id TEXT,
 ceiling INTEGER NOT NULL DEFAULT 0 CHECK(ceiling >= 0),
 artifact TEXT,
 reason TEXT,
 PRIMARY KEY(run_id,name)
);

CREATE TABLE IF NOT EXISTS submissions (
 request_id TEXT PRIMARY KEY,
 run_id TEXT NOT NULL UNIQUE REFERENCES runs(id)
);

CREATE TABLE IF NOT EXISTS budget_records (
 id INTEGER PRIMARY KEY,
 run_id TEXT NOT NULL,
 step TEXT NOT NULL,
 ceiling INTEGER NOT NULL CHECK(ceiling > 0),
 disposition TEXT NOT NULL CHECK(disposition IN ('reserved','exposure')),
 created INTEGER NOT NULL DEFAULT (unixepoch()),
 FOREIGN KEY(run_id,step) REFERENCES steps(run_id,name),
 UNIQUE(run_id,step)
);

CREATE TABLE IF NOT EXISTS events (
 id INTEGER PRIMARY KEY,
 run_id TEXT NOT NULL REFERENCES runs(id),
 stage TEXT NOT NULL,
 message TEXT NOT NULL,
 created INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE INDEX IF NOT EXISTS runs_schedule ON runs(state,created);
CREATE INDEX IF NOT EXISTS events_by_run ON events(run_id,id);

-- Explicit replacements archive a terminal provider receipt and its estimated
-- charge before opening a new attempt at the same logical shot.
CREATE TABLE IF NOT EXISTS replaced_attempts (
 id INTEGER PRIMARY KEY,
 run_id TEXT NOT NULL,
 step TEXT NOT NULL,
 request_id TEXT NOT NULL,
 ceiling INTEGER NOT NULL CHECK(ceiling > 0),
 created INTEGER NOT NULL,
 replaced INTEGER NOT NULL DEFAULT (unixepoch()),
 FOREIGN KEY(run_id,step) REFERENCES steps(run_id,name),
 UNIQUE(run_id,step,request_id)
);
CREATE TABLE IF NOT EXISTS replaced_narration_attempts (
 run_id TEXT NOT NULL,
 step TEXT NOT NULL,
 reason TEXT NOT NULL,
 ceiling INTEGER NOT NULL CHECK(ceiling > 0),
 created INTEGER NOT NULL,
 replaced INTEGER NOT NULL DEFAULT (unixepoch()),
 PRIMARY KEY(run_id,step),
 FOREIGN KEY(run_id,step) REFERENCES steps(run_id,name)
);
CREATE TABLE IF NOT EXISTS replaced_script_attempts (
 run_id TEXT NOT NULL,
 step TEXT NOT NULL CHECK(step = 'script'),
 reason TEXT NOT NULL,
 ceiling INTEGER NOT NULL CHECK(ceiling > 0),
 created INTEGER NOT NULL,
 replaced INTEGER NOT NULL DEFAULT (unixepoch()),
 PRIMARY KEY(run_id,step),
 FOREIGN KEY(run_id,step) REFERENCES steps(run_id,name)
);
-- V3 uses an independent graph queue, but shares account spending authority.
-- Installing this before the view makes every Store open preserve V3 exposure.
CREATE TABLE IF NOT EXISTS v3_spend_reservations (
 attempt_id TEXT PRIMARY KEY,
 scope TEXT NOT NULL,
 run_id TEXT NOT NULL,
 revision_id TEXT NOT NULL,
 request_digest TEXT NOT NULL,
 quote_digest TEXT NOT NULL,
 quote_json TEXT NOT NULL,
 credential_version TEXT NOT NULL,
 provider_model TEXT NOT NULL,
 authorized_cents INTEGER NOT NULL CHECK(authorized_cents>0),
 run_cap_cents INTEGER NOT NULL CHECK(run_cap_cents>0),
 ceiling INTEGER NOT NULL CHECK(ceiling>=0),
 state TEXT NOT NULL CHECK(state IN ('prepared','dispatching','accepted','uncertain','settled','released','corrected')),
 disposition TEXT NOT NULL CHECK(disposition IN ('reserved','exposure')),
 receipt_ref TEXT,
 created INTEGER NOT NULL DEFAULT (unixepoch()),
 updated INTEGER NOT NULL DEFAULT (unixepoch()),
 billing_at INTEGER,
 version INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS v3_spend_scope ON v3_spend_reservations(scope,run_id);
CREATE TABLE IF NOT EXISTS v3_spend_events (
 id INTEGER PRIMARY KEY,
 attempt_id TEXT NOT NULL REFERENCES v3_spend_reservations(attempt_id),
 action TEXT NOT NULL,
 actor TEXT NOT NULL,
 reason TEXT NOT NULL,
 evidence_ref TEXT,
 before_json TEXT NOT NULL,
 after_json TEXT NOT NULL,
 created INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TABLE IF NOT EXISTS v3_spend_evidence (
 evidence_id TEXT NOT NULL,
 attempt_id TEXT NOT NULL REFERENCES v3_spend_reservations(attempt_id),
 digest TEXT NOT NULL,
 evidence_json TEXT NOT NULL,
 PRIMARY KEY(evidence_id,attempt_id)
);
CREATE TABLE IF NOT EXISTS v3_spend_holds (
 attempt_id TEXT PRIMARY KEY REFERENCES v3_spend_reservations(attempt_id),
 reason TEXT NOT NULL,
 created INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TRIGGER IF NOT EXISTS v3_spend_events_immutable_update BEFORE UPDATE ON v3_spend_events
 BEGIN SELECT RAISE(ABORT,'Spending audit events are immutable'); END;
CREATE TRIGGER IF NOT EXISTS v3_spend_events_immutable_delete BEFORE DELETE ON v3_spend_events
 BEGIN SELECT RAISE(ABORT,'Spending audit events are immutable'); END;
CREATE TRIGGER IF NOT EXISTS v3_spend_evidence_immutable_update BEFORE UPDATE ON v3_spend_evidence
 BEGIN SELECT RAISE(ABORT,'Spending evidence is immutable'); END;
CREATE TRIGGER IF NOT EXISTS v3_spend_evidence_immutable_delete BEFORE DELETE ON v3_spend_evidence
 BEGIN SELECT RAISE(ABORT,'Spending evidence is immutable'); END;
BEGIN IMMEDIATE;
DROP VIEW IF EXISTS all_exposure;
CREATE VIEW all_exposure AS
 SELECT run_id,step,ceiling,disposition,created FROM budget_records
 UNION ALL
 SELECT run_id,step,ceiling,'exposure' AS disposition,created FROM replaced_attempts
 UNION ALL
 SELECT run_id,step,ceiling,'exposure' AS disposition,created FROM replaced_narration_attempts
 UNION ALL
 SELECT run_id,step,ceiling,'exposure' AS disposition,created FROM replaced_script_attempts
 UNION ALL
 SELECT run_id,attempt_id AS step,ceiling,disposition,
        coalesce(billing_at,created) AS created FROM v3_spend_reservations;
COMMIT;


CREATE TABLE IF NOT EXISTS workspace_settings (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    name TEXT NOT NULL,
    brief TEXT NOT NULL,
    voice TEXT NOT NULL,
    cap INTEGER NOT NULL CHECK(cap BETWEEN 400 AND 10000)
);

CREATE TABLE IF NOT EXISTS topic_suggestion_attempts (
 workspace_id TEXT NOT NULL,
 created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS topic_suggestion_attempts_created ON topic_suggestion_attempts(created);

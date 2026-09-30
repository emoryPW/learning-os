-- Learning OS schema v1.
-- Conventions:
--   * Instants are UTC strings in the FIXED format YYYY-MM-DDTHH:MM:SS.ffffffZ (lexicographic order == chronological order).
--   * Local calendar dates are 'YYYY-MM-DD', local wall-clock times 'HH:MM' (interpreted in the configured IANA timezone).
--   * JSON columns are TEXT holding JSON.
--   * Actual work records are NEVER hard-deleted by plan operations; plan blocks are never hard-deleted (soft 'cancelled').

CREATE TABLE settings (
  key         TEXT PRIMARY KEY,
  value_json  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);

-- One row per accepted change to the PLAN (blocks / templates / plan-affecting settings). Version 1 = seed.
CREATE TABLE plan_versions (
  version            INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at         TEXT NOT NULL,
  source             TEXT NOT NULL CHECK (source IN ('seed','manual','proposal','undo','settings','stable_phase','restore')),
  actor              TEXT NOT NULL DEFAULT 'user',
  summary            TEXT NOT NULL,
  reason             TEXT,
  proposal_id        TEXT,
  undo_of_version    INTEGER,
  undone_by_version  INTEGER
);

CREATE TABLE plan_changes (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  version     INTEGER NOT NULL REFERENCES plan_versions(version),
  seq         INTEGER NOT NULL,
  entity      TEXT NOT NULL CHECK (entity IN ('block','template_set','setting')),
  entity_id   TEXT NOT NULL,
  op          TEXT NOT NULL,          -- create | update | cancel | restore | deactivate | activate | set
  before_json TEXT,
  after_json  TEXT,
  reason      TEXT
);
CREATE INDEX idx_plan_changes_version ON plan_changes(version, seq);

-- Weekly template, versioned by local effective date. The active set for a date d is the active set with max(effective_from) <= d.
CREATE TABLE template_sets (
  id              TEXT PRIMARY KEY,
  effective_from  TEXT NOT NULL,
  active          INTEGER NOT NULL DEFAULT 1,
  budget_json     TEXT NOT NULL,      -- {"coding":450,...} minutes per week per budget group
  timezone        TEXT NOT NULL,
  label           TEXT,
  created_version INTEGER,
  created_at      TEXT NOT NULL
);

CREATE TABLE template_blocks (
  id                  TEXT PRIMARY KEY,
  set_id              TEXT NOT NULL REFERENCES template_sets(id),
  slot_key            TEXT NOT NULL,   -- e.g. 'mon-A', 'wed-51046'; stable across sets
  weekday             INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),  -- 0 = Monday
  start_time          TEXT NOT NULL,
  end_time            TEXT NOT NULL,
  kind                TEXT NOT NULL CHECK (kind IN ('work','class','break','flex')),
  title               TEXT NOT NULL,
  category            TEXT,
  definition_of_done  TEXT,
  depth               TEXT CHECK (depth IS NULL OR depth IN ('deep','regular')),
  protected           INTEGER NOT NULL DEFAULT 0,
  course_code         TEXT,
  location            TEXT,
  note                TEXT,
  sort                INTEGER NOT NULL DEFAULT 0,
  UNIQUE (set_id, slot_key)
);

-- Materialized, dated plan blocks. IDs are stable (deterministic for template blocks: 'b_YYYYMMDD_<slot_key with - -> _>').
CREATE TABLE plan_blocks (
  id                  TEXT PRIMARY KEY,
  date                TEXT NOT NULL,
  start_time          TEXT NOT NULL,
  end_time            TEXT NOT NULL,
  kind                TEXT NOT NULL CHECK (kind IN ('work','class','break','flex')),
  title               TEXT NOT NULL,
  category            TEXT,
  definition_of_done  TEXT,
  depth               TEXT CHECK (depth IS NULL OR depth IN ('deep','regular')),
  protected           INTEGER NOT NULL DEFAULT 0,
  course_code         TEXT,
  location            TEXT,
  note                TEXT,                -- private annotation (not a plan change)
  output_link         TEXT,                -- private annotation (not a plan change)
  status              TEXT NOT NULL DEFAULT 'planned' CHECK (status IN ('planned','done','partial','skipped','cancelled')),
  status_updated_at   TEXT,
  origin              TEXT NOT NULL CHECK (origin IN ('template','custom')),
  slot_key            TEXT,
  template_set_id     TEXT REFERENCES template_sets(id),
  customized          INTEGER NOT NULL DEFAULT 0,   -- 1 once edited individually ("this time only")
  created_version     INTEGER,
  updated_version     INTEGER,
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL,
  UNIQUE (date, slot_key)
);
CREATE INDEX idx_plan_blocks_date ON plan_blocks(date, start_time);

CREATE TABLE records (
  id               TEXT PRIMARY KEY,
  block_id         TEXT REFERENCES plan_blocks(id) ON DELETE SET NULL,
  timer_id         TEXT,
  category         TEXT NOT NULL,
  title            TEXT,
  tags_json        TEXT NOT NULL DEFAULT '[]',
  level            TEXT NOT NULL,          -- key of effort level: deep | normal | low | rest
  weight_snapshot  REAL NOT NULL,          -- weight at the time of saving; never rewritten by settings changes
  start_utc        TEXT NOT NULL,          -- first segment start
  end_utc          TEXT NOT NULL,          -- last segment end
  duration_seconds REAL NOT NULL CHECK (duration_seconds >= 0),   -- sum of segments (pauses excluded)
  source           TEXT NOT NULL CHECK (source IN ('timer','manual')),
  is_class         INTEGER NOT NULL DEFAULT 0,
  note             TEXT,
  output_link      TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  deleted_at       TEXT
);
CREATE INDEX idx_records_block ON records(block_id);
CREATE INDEX idx_records_time ON records(start_utc, end_utc);

-- Active (non-paused) intervals of a record. Overlap detection, midnight/DST splitting and effort use these.
CREATE TABLE record_segments (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  record_id  TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
  start_utc  TEXT NOT NULL,
  end_utc    TEXT NOT NULL,
  CHECK (end_utc > start_utc)
);
CREATE INDEX idx_segments_time ON record_segments(start_utc, end_utc);
CREATE INDEX idx_segments_record ON record_segments(record_id);

CREATE TABLE timers (
  id            TEXT PRIMARY KEY,
  status        TEXT NOT NULL CHECK (status IN ('running','paused','pending','confirmed','discarded')),
  block_id      TEXT REFERENCES plan_blocks(id) ON DELETE SET NULL,
  category      TEXT,
  title         TEXT,
  started_utc   TEXT NOT NULL,
  stopped_utc   TEXT,
  last_seen_utc TEXT NOT NULL,             -- last heartbeat / interaction from a browser
  record_id     TEXT REFERENCES records(id),
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
-- At most ONE active timer (running or paused) system-wide, enforced by the database, across tabs/processes.
CREATE UNIQUE INDEX uq_one_active_timer ON timers((1)) WHERE status IN ('running','paused');

CREATE TABLE timer_segments (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  timer_id   TEXT NOT NULL REFERENCES timers(id) ON DELETE CASCADE,
  start_utc  TEXT NOT NULL,
  end_utc    TEXT                          -- NULL = currently open
);
CREATE INDEX idx_timer_segments_timer ON timer_segments(timer_id);

CREATE TABLE day_logs (
  date               TEXT PRIMARY KEY,
  done_text          TEXT,
  blocked_text       TEXT,
  tomorrow_text      TEXT,
  focus_json         TEXT NOT NULL DEFAULT '[]',   -- up to 3 plan block ids ("today's most important")
  day_type_override  TEXT CHECK (day_type_override IS NULL OR day_type_override IN ('focus','class','recovery')),
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL
);

CREATE TABLE audit_log (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          TEXT NOT NULL,
  entity      TEXT NOT NULL,     -- record | block_status | block_annotation | day_log | setting | timer | backup | token | proposal
  entity_id   TEXT NOT NULL,
  action      TEXT NOT NULL,     -- create | update | delete | restore | rotate | ...
  actor       TEXT NOT NULL,     -- user | api | proposal | system
  before_json TEXT,
  after_json  TEXT,
  note        TEXT
);
CREATE INDEX idx_audit_entity ON audit_log(entity, entity_id, id);

-- Pending / decided AI proposals. Stored separately from the effective plan.
CREATE TABLE proposals (
  id               TEXT PRIMARY KEY,           -- the client-supplied proposal_id (UUID)
  status           TEXT NOT NULL CHECK (status IN ('pending','applied','rejected')),
  source           TEXT NOT NULL,              -- api | cli | ui
  payload_json     TEXT NOT NULL,
  payload_sha256   TEXT NOT NULL,
  base_plan_version INTEGER NOT NULL,
  summary          TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  applied_version  INTEGER,
  applied_at       TEXT,
  rejected_at      TEXT,
  rebased_from     TEXT,
  last_preview_json TEXT
);

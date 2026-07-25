-- worktracker schema. Source of truth = `segments`; `daily_rollup` is a
-- rebuildable cache. WAL + NORMAL so the collector and dashboard can share
-- the file concurrently (validated by real-world trackers; see docs/doc.md §5).

PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS categories (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT    NOT NULL UNIQUE,
    is_work INTEGER NOT NULL DEFAULT 1,
    color   TEXT    NOT NULL DEFAULT '#888888'
);

-- `source` records who wrote the rule: 'seed' (shipped defaults), 'calibration'
-- (the calibrate flow), 'correction' (a one-off reclassify in the dashboard),
-- 'manual' (rules CLI). Calibration is re-runnable because it can delete only
-- its own rows. db.init_db ALTERs this column in on pre-existing databases.
CREATE TABLE IF NOT EXISTS rules (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    priority    INTEGER NOT NULL DEFAULT 100,
    match_type  TEXT    NOT NULL CHECK (match_type IN ('app', 'url', 'title')),
    pattern     TEXT    NOT NULL,
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    source      TEXT    NOT NULL DEFAULT 'manual'
);

-- Extra AND-ed conditions on a rule, so "Chrome AND title contains Jira" is
-- expressible. A rule with no rows here behaves exactly as before. `negate`
-- inverts the test, giving "Chrome AND title does NOT contain YouTube".
CREATE TABLE IF NOT EXISTS rule_conditions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id    INTEGER NOT NULL REFERENCES rules(id) ON DELETE CASCADE,
    match_type TEXT    NOT NULL CHECK (match_type IN ('app', 'url', 'title')),
    pattern    TEXT    NOT NULL,
    negate     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_rule_conditions_rule
    ON rule_conditions(rule_id);

CREATE TABLE IF NOT EXISTS segments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    start_ts      REAL    NOT NULL,
    end_ts        REAL    NOT NULL,
    app_bundle_id TEXT,
    app_name      TEXT,
    window_title  TEXT,
    url           TEXT,
    is_idle       INTEGER NOT NULL DEFAULT 0,
    category_id   INTEGER REFERENCES categories(id)
);
CREATE INDEX IF NOT EXISTS idx_segments_start ON segments(start_ts);
CREATE INDEX IF NOT EXISTS idx_segments_cat   ON segments(category_id);

-- category_id 0 = uncategorized, app_name '' = unknown (NOT NULL so the
-- composite PK dedupes correctly — NULLs are distinct in SQLite). db.py
-- maps these sentinels to/from None at the API boundary.
CREATE TABLE IF NOT EXISTS daily_rollup (
    date         TEXT    NOT NULL,          -- 'YYYY-MM-DD' local
    category_id  INTEGER NOT NULL DEFAULT 0,
    app_name     TEXT    NOT NULL DEFAULT '',
    work_seconds INTEGER NOT NULL DEFAULT 0,
    idle_seconds INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (date, category_id, app_name)
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

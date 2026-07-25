"""Data-access layer. Pure stdlib (sqlite3) — imports on any OS.

All persistence goes through these functions; modules never write raw SQL
elsewhere. Connections use Row factory so callers can index by column name.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Optional

from .models import Category, Condition, Rule, Segment

DEFAULT_DB_PATH = "~/.worktracker/worktracker.db"
_SCHEMA = Path(__file__).with_name("schema.sql")

# Bump whenever schema.sql or _migrate() changes. Stored in the file's
# `PRAGMA user_version`, so any connection can tell in one cheap read whether
# the database it just opened is older than the code opening it.
#   1 -> original schema
#   2 -> rules.source column + rule_conditions table (compound rules)
SCHEMA_VERSION = 2


def connect(path: str = DEFAULT_DB_PATH, *,
            check_same_thread: bool = True) -> sqlite3.Connection:
    """Open (creating parent dirs) and return a connection with sane pragmas.

    Pass ``check_same_thread=False`` for the daemon, which writes from both its
    run-loop thread and a backstop timer thread (access there is serialized by
    the daemon's lock). Other callers (CLI, dashboard, tests) keep the safe
    default of one-thread-per-connection.
    """
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    # Self-heal an out-of-date file. Only the daemon used to call init_db, so a
    # database created by an older version would otherwise reach the dashboard,
    # menubar, report and rules CLI without the columns those code paths now
    # expect — and fail at the first write. The check is a single integer read
    # in the common case.
    if _user_version(conn) != SCHEMA_VERSION:
        init_db(conn)
    return conn


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def init_db(conn: sqlite3.Connection) -> None:
    """Create all tables/indexes if absent, migrate, and stamp the version.

    Idempotent, so it is safe to call on every connection and on every start.
    """
    conn.executescript(_SCHEMA.read_text())
    _migrate(conn)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION:d}")
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that CREATE TABLE IF NOT EXISTS cannot add to an existing
    database. Each step is guarded by a check, so this is safe to re-run.

    Tables themselves are handled by schema.sql's CREATE TABLE IF NOT EXISTS;
    only *column* additions to pre-existing tables need to live here.
    """
    if not _table_exists(conn, "rules"):
        return                                  # fresh file: schema.sql did it
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(rules)")}
    if "source" not in cols:
        conn.execute(
            "ALTER TABLE rules ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone()
    return row is not None


# --- segments --------------------------------------------------------------
def insert_segment(conn: sqlite3.Connection, seg: Segment) -> int:
    cur = conn.execute(
        """INSERT INTO segments
           (start_ts, end_ts, app_bundle_id, app_name, window_title, url,
            is_idle, category_id)
           VALUES (?,?,?,?,?,?,?,?)""",
        (seg.start_ts, seg.end_ts, seg.app_bundle_id, seg.app_name,
         seg.window_title, seg.url, int(seg.is_idle), seg.category_id),
    )
    conn.commit()
    return int(cur.lastrowid)


def query_segments(conn: sqlite3.Connection, start_ts: float,
                   end_ts: float) -> list[Segment]:
    rows = conn.execute(
        """SELECT * FROM segments
           WHERE start_ts < ? AND end_ts > ?
           ORDER BY start_ts""",
        (end_ts, start_ts),
    ).fetchall()
    return [_row_to_segment(r) for r in rows]


def update_segment_category(conn: sqlite3.Connection, segment_id: int,
                            category_id: Optional[int]) -> None:
    conn.execute("UPDATE segments SET category_id = ? WHERE id = ?",
                 (category_id, segment_id))
    conn.commit()


def _row_to_segment(r: sqlite3.Row) -> Segment:
    return Segment(
        id=r["id"], start_ts=r["start_ts"], end_ts=r["end_ts"],
        app_bundle_id=r["app_bundle_id"], app_name=r["app_name"],
        window_title=r["window_title"], url=r["url"],
        is_idle=bool(r["is_idle"]), category_id=r["category_id"],
    )


# --- categories ------------------------------------------------------------
def insert_category(conn: sqlite3.Connection, cat: Category) -> int:
    cur = conn.execute(
        "INSERT INTO categories (name, is_work, color) VALUES (?,?,?)",
        (cat.name, int(cat.is_work), cat.color),
    )
    conn.commit()
    return int(cur.lastrowid)


def list_categories(conn: sqlite3.Connection) -> list[Category]:
    rows = conn.execute("SELECT * FROM categories ORDER BY name").fetchall()
    return [Category(id=r["id"], name=r["name"], is_work=bool(r["is_work"]),
                     color=r["color"]) for r in rows]


def get_category_by_name(conn: sqlite3.Connection,
                         name: str) -> Optional[Category]:
    r = conn.execute("SELECT * FROM categories WHERE name = ?",
                     (name,)).fetchone()
    return None if r is None else Category(
        id=r["id"], name=r["name"], is_work=bool(r["is_work"]), color=r["color"])


def set_category_color(conn: sqlite3.Connection, category_id: int,
                       color: str) -> None:
    conn.execute("UPDATE categories SET color = ? WHERE id = ?",
                 (color, category_id))
    conn.commit()


def set_category_work(conn: sqlite3.Connection, category_id: int,
                      is_work: bool) -> None:
    conn.execute("UPDATE categories SET is_work = ? WHERE id = ?",
                 (int(is_work), category_id))
    conn.commit()


# --- rules -----------------------------------------------------------------
def insert_rule(conn: sqlite3.Connection, rule: Rule) -> int:
    """Insert a rule plus any attached conditions, and return its new id."""
    cur = conn.execute(
        """INSERT INTO rules (priority, match_type, pattern, category_id, source)
           VALUES (?,?,?,?,?)""",
        (rule.priority, rule.match_type, rule.pattern, rule.category_id,
         getattr(rule, "source", "manual")),
    )
    rule_id = int(cur.lastrowid)
    for c in getattr(rule, "conditions", ()):
        conn.execute(
            """INSERT INTO rule_conditions (rule_id, match_type, pattern, negate)
               VALUES (?,?,?,?)""",
            (rule_id, c.match_type, c.pattern, int(c.negate)),
        )
    conn.commit()
    return rule_id


def list_rules(conn: sqlite3.Connection) -> list[Rule]:
    """Rules ordered by priority ascending (highest priority first), each with
    its conditions attached. Conditions are fetched in one pass and grouped in
    Python so this stays a single extra query regardless of rule count."""
    conds: dict[int, list[Condition]] = {}
    for r in conn.execute("SELECT * FROM rule_conditions ORDER BY id"):
        conds.setdefault(r["rule_id"], []).append(Condition(
            id=r["id"], rule_id=r["rule_id"], match_type=r["match_type"],
            pattern=r["pattern"], negate=bool(r["negate"])))

    rows = conn.execute(
        "SELECT * FROM rules ORDER BY priority ASC, id ASC").fetchall()
    keys = rows[0].keys() if rows else ()
    return [Rule(id=r["id"], priority=r["priority"], match_type=r["match_type"],
                 pattern=r["pattern"], category_id=r["category_id"],
                 source=(r["source"] if "source" in keys else "manual"),
                 conditions=conds.get(r["id"], []))
            for r in rows]


def delete_rule(conn: sqlite3.Connection, rule_id: int) -> None:
    # Conditions cascade, but only when foreign_keys is ON — delete explicitly
    # so this is correct regardless of the connection's pragma state.
    conn.execute("DELETE FROM rule_conditions WHERE rule_id = ?", (rule_id,))
    conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
    conn.commit()


def delete_rules_by_source(conn: sqlite3.Connection, source: str) -> int:
    """Delete every rule written by ``source`` and return how many. Lets the
    calibrate flow reset just its own rules without touching seeds."""
    ids = [int(r["id"]) for r in
           conn.execute("SELECT id FROM rules WHERE source = ?", (source,))]
    for rule_id in ids:
        conn.execute("DELETE FROM rule_conditions WHERE rule_id = ?", (rule_id,))
    conn.execute("DELETE FROM rules WHERE source = ?", (source,))
    conn.commit()
    return len(ids)


# --- rollups ---------------------------------------------------------------
def upsert_rollup(conn: sqlite3.Connection, date: str,
                  category_id: Optional[int], app_name: Optional[str],
                  work_seconds: int, idle_seconds: int) -> None:
    # None -> sentinel so the composite PK dedupes (NULLs are distinct in SQLite)
    cid = 0 if category_id is None else category_id
    app = "" if app_name is None else app_name
    conn.execute(
        """INSERT INTO daily_rollup
               (date, category_id, app_name, work_seconds, idle_seconds)
           VALUES (?,?,?,?,?)
           ON CONFLICT(date, category_id, app_name) DO UPDATE SET
               work_seconds = excluded.work_seconds,
               idle_seconds = excluded.idle_seconds""",
        (date, cid, app, work_seconds, idle_seconds),
    )
    conn.commit()


def query_rollup(conn: sqlite3.Connection, date: str) -> list[dict]:
    """Rows for `date` as dicts; sentinels mapped back to None
    (category_id 0 -> None, app_name '' -> None)."""
    rows = conn.execute("SELECT * FROM daily_rollup WHERE date = ?",
                        (date,)).fetchall()
    out = []
    for r in rows:
        out.append({
            "date": r["date"],
            "category_id": None if r["category_id"] == 0 else r["category_id"],
            "app_name": None if r["app_name"] == "" else r["app_name"],
            "work_seconds": r["work_seconds"],
            "idle_seconds": r["idle_seconds"],
        })
    return out


def clear_rollup(conn: sqlite3.Connection, date: str) -> None:
    conn.execute("DELETE FROM daily_rollup WHERE date = ?", (date,))
    conn.commit()


# --- settings --------------------------------------------------------------
def get_setting(conn: sqlite3.Connection, key: str,
                default: Optional[str] = None) -> Optional[str]:
    r = conn.execute("SELECT value FROM settings WHERE key = ?",
                     (key,)).fetchone()
    return default if r is None else r["value"]


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """INSERT INTO settings (key, value) VALUES (?,?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
        (key, value),
    )
    conn.commit()

"""Tests for worktracker.aggregate.

Builds a day of segments on the in-memory `conn` fixture and checks the
per-category / per-app totals, the work/idle split, work_seconds_for, and that
rebuild_rollup populates daily_rollup. All timestamps are derived from the same
local-time conversion the module uses, so the suite is timezone-independent.
"""
from datetime import datetime, timedelta

from worktracker import aggregate, db
from worktracker.models import Category, Segment

DATE = "2026-06-30"


def _epoch(date: str, hour: float) -> float:
    """Epoch seconds for `hour` (may be fractional / negative / >24) into the
    local day `date` — mirrors aggregate._day_bounds semantics."""
    midnight = datetime.strptime(date, "%Y-%m-%d")
    return (midnight + timedelta(hours=hour)).timestamp()


def _seed_categories(conn):
    coding = db.insert_category(conn, Category(name="Coding", is_work=True))
    comms = db.insert_category(conn, Category(name="Comms", is_work=True))
    browsing = db.insert_category(conn, Category(name="Browsing", is_work=False))
    return coding, comms, browsing


def _add(conn, h0, h1, app, cat=None, idle=False, date=DATE):
    db.insert_segment(conn, Segment(
        start_ts=_epoch(date, h0), end_ts=_epoch(date, h1),
        app_name=app, category_id=cat, is_idle=idle,
    ))


def test_day_bounds_span_24h():
    start, end = aggregate._day_bounds(DATE)
    assert end - start == 24 * 3600


def test_rollup_day_category_totals_and_split(conn):
    coding, comms, browsing = _seed_categories(conn)
    # 2h coding, 1h comms (both work), 30m browsing (non-work => not counted),
    # plus a 15m idle segment (counts as idle, never as work).
    _add(conn, 9, 11, "VS Code", coding)
    _add(conn, 11, 12, "Slack", comms)
    _add(conn, 13, 13.5, "Chrome", browsing)
    _add(conn, 12, 12.25, "VS Code", coding, idle=True)

    totals = aggregate.rollup_day(conn, DATE)
    by_name = {t.category_name: t for t in totals}

    assert by_name["Coding"].work_seconds == 2 * 3600
    assert by_name["Coding"].idle_seconds == 15 * 60   # idle bucketed by category
    assert by_name["Coding"].active_seconds == 2 * 3600
    assert by_name["Comms"].work_seconds == 3600
    # Browsing is not a work category: not work_seconds, but its active time is
    # still reported via active_seconds so the category breakdown is complete.
    assert by_name["Browsing"].work_seconds == 0
    assert by_name["Browsing"].idle_seconds == 0
    assert by_name["Browsing"].active_seconds == 30 * 60
    # Sorted by descending active_seconds: Coding (7200) before Comms (3600).
    assert totals[0].category_name == "Coding"


def test_work_seconds_for_sums_only_work_non_idle(conn):
    coding, comms, browsing = _seed_categories(conn)
    _add(conn, 9, 11, "VS Code", coding)      # 2h work
    _add(conn, 11, 12, "Slack", comms)        # 1h work
    _add(conn, 13, 14, "Chrome", browsing)    # non-work, excluded
    _add(conn, 14, 14.5, "VS Code", coding, idle=True)  # idle, excluded

    assert aggregate.work_seconds_for(conn, DATE) == 3 * 3600


def test_app_totals_exclude_idle_and_sort(conn):
    coding, comms, _ = _seed_categories(conn)
    _add(conn, 9, 11, "VS Code", coding)              # 2h active
    _add(conn, 11, 12, "Slack", comms)                # 1h active
    _add(conn, 12, 12.5, "VS Code", coding, idle=True)  # idle: excluded

    apps = aggregate.app_totals(conn, DATE)
    by_app = {a.app_name: a.seconds for a in apps}
    assert by_app == {"VS Code": 2 * 3600, "Slack": 3600}
    assert apps[0].app_name == "VS Code"  # sorted desc by seconds


def test_segments_clipped_to_day(conn):
    coding, _, _ = _seed_categories(conn)
    # Straddles midnight at the start: only the in-day hour (00:00–01:00) counts.
    _add(conn, -1, 1, "VS Code", coding)
    # Straddles midnight at the end: only 23:00–24:00 counts.
    _add(conn, 23, 25, "VS Code", coding)
    assert aggregate.work_seconds_for(conn, DATE) == 2 * 3600


def test_segments_from_other_days_excluded(conn):
    coding, _, _ = _seed_categories(conn)
    _add(conn, 10, 11, "VS Code", coding)                  # in-day: 1h
    _add(conn, 10, 11, "VS Code", coding, date="2026-06-29")  # prior day
    _add(conn, 10, 11, "VS Code", coding, date="2026-07-01")  # next day
    assert aggregate.work_seconds_for(conn, DATE) == 3600


def test_uncategorized_segment_buckets_under_none(conn):
    _seed_categories(conn)
    _add(conn, 9, 10, "Unknownerapp", cat=None)  # no category
    totals = aggregate.rollup_day(conn, DATE)
    misc = [t for t in totals if t.category_id is None]
    assert len(misc) == 1
    assert misc[0].category_name == "Uncategorized"
    # Unknown-category active time is not counted as work.
    assert misc[0].work_seconds == 0


def test_rebuild_rollup_populates_daily_rollup(conn):
    coding, comms, browsing = _seed_categories(conn)
    _add(conn, 9, 11, "VS Code", coding)
    _add(conn, 11, 12, "Slack", comms)
    _add(conn, 12, 12.25, "VS Code", coding, idle=True)
    _add(conn, 13, 13.5, "Chrome", browsing)

    # Nothing cached yet.
    assert db.query_rollup(conn, DATE) == []

    aggregate.rebuild_rollup(conn, DATE)
    rows = db.query_rollup(conn, DATE)
    assert rows, "rebuild_rollup should populate daily_rollup"

    # Total work_seconds in the cache equals the work computed directly.
    cached_work = sum(r["work_seconds"] for r in rows)
    assert cached_work == aggregate.work_seconds_for(conn, DATE) == 3 * 3600
    # Idle time is preserved in the cache.
    cached_idle = sum(r["idle_seconds"] for r in rows)
    assert cached_idle == 15 * 60

    # A specific (category, app) cell is present and correct.
    coding_vscode = [
        r for r in rows
        if r["category_id"] == coding and r["app_name"] == "VS Code"
    ]
    assert len(coding_vscode) == 1
    assert coding_vscode[0]["work_seconds"] == 2 * 3600


def test_rebuild_rollup_is_idempotent(conn):
    coding, _, _ = _seed_categories(conn)
    _add(conn, 9, 11, "VS Code", coding)

    aggregate.rebuild_rollup(conn, DATE)
    first = db.query_rollup(conn, DATE)
    aggregate.rebuild_rollup(conn, DATE)   # clears + rewrites, no duplication
    second = db.query_rollup(conn, DATE)

    assert len(first) == len(second)
    assert sum(r["work_seconds"] for r in second) == 2 * 3600


def test_hourly_active_splits_across_hours_and_excludes_idle(conn):
    coding, _, _ = _seed_categories(conn)
    _add(conn, 9, 11, "VS Code", coding)                 # 2h active over hrs 9,10
    _add(conn, 11, 11.5, "VS Code", coding, idle=True)   # idle -> excluded
    h = aggregate.hourly_active(conn, DATE)
    assert len(h) == 24
    assert h[9] == 3600 and h[10] == 3600 and h[11] == 0
    assert sum(h) == 2 * 3600


def test_day_summary_metrics(conn):
    coding, comms, browsing = _seed_categories(conn)
    _add(conn, 9, 10, "VS Code", coding)      # \ contiguous focus run 9:00-10:30
    _add(conn, 10, 10.5, "Slack", comms)      # /  (1h30m), a switch
    _add(conn, 12, 13, "Chrome", browsing)    # gap -> new run, non-work
    s = aggregate.day_summary(conn, DATE)
    assert s["active_sec"] == int(2.5 * 3600)
    assert s["work_sec"] == int(1.5 * 3600)       # browsing is not work
    assert s["idle_sec"] == 0
    assert s["first_min"] == 9 * 60 and s["last_min"] == 13 * 60
    assert s["switches"] == 3
    assert s["distinct_apps"] == 3
    assert s["longest_focus_sec"] == int(1.5 * 3600)
    assert s["peak_hour"] in (9, 12)              # both have a full active hour


def test_range_summary_shape_and_totals(conn):
    coding, _, _ = _seed_categories(conn)
    _add(conn, 9, 10, "VS Code", coding)          # 1h on DATE
    data = aggregate.range_summary(conn, DATE, 3)
    assert len(data["days"]) == 3
    assert data["days"][-1]["date"] == DATE
    assert data["days"][-1]["active_sec"] == 3600
    assert len(data["days"][-1]["by_hour"]) == 24
    assert data["active_total_sec"] == 3600
    assert any(a["app"] == "VS Code" for a in data["top_apps"])


def test_claude_usage_counts_app_and_domain(conn):
    _add(conn, 9, 10, "Claude")                              # Claude app, 1h
    db.insert_segment(conn, Segment(
        start_ts=_epoch(DATE, 11), end_ts=_epoch(DATE, 11.5),
        app_name="Comet", url="claude.ai"))                  # claude.ai tab, 30m
    _add(conn, 12, 13, "Comet")                              # other browsing, 1h
    u = aggregate.claude_usage(conn, DATE, 7)
    assert u["today_sec"] == int(1.5 * 3600)
    assert u["today_sessions"] == 2                          # 09:00 and 11:00 (>5m gap)
    assert abs(u["today_share"] - 0.6) < 0.02                # 1.5h of 2.5h active
    assert len(u["week"]) == 7
    assert u["week"][-1]["date"] == DATE
    assert u["week"][-1]["sec"] == int(1.5 * 3600)

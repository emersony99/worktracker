"""Daily aggregation: turn raw `segments` into per-category / per-app totals
and a rebuildable `daily_rollup` cache.

Pure logic over the DAL (`db`), so it runs and tests on any OS. A `date` is a
local calendar day as 'YYYY-MM-DD'; we resolve its [start, end) epoch bounds in
*local* time, pull overlapping segments, and clip each segment's duration to
the day so a run that straddles midnight only counts its in-day portion.

Definitions (match INTERFACES.md):
- work_seconds = time in non-idle segments whose category is a work category.
- idle_seconds = time in segments flagged is_idle (regardless of category).
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .models import AppTotal, CategoryTotal


def _day_bounds(date: str) -> tuple[float, float]:
    """Return [start, end) epoch-second bounds for the local calendar day.

    A naive datetime's .timestamp() interprets it in the system local zone,
    which is exactly the semantics we want for a 'YYYY-MM-DD' local date.
    """
    midnight = datetime.strptime(date, "%Y-%m-%d")
    start = midnight.timestamp()
    end = (midnight + timedelta(days=1)).timestamp()
    return start, end


def _clipped_duration(seg, start: float, end: float) -> float:
    """Duration of `seg` clipped to [start, end); 0.0 if it doesn't overlap."""
    lo = max(seg.start_ts, start)
    hi = min(seg.end_ts, end)
    return max(0.0, hi - lo)


def _category_index(conn):
    """Map category_id -> (name, is_work) from db.list_categories."""
    from . import db
    return {c.id: (c.name, c.is_work) for c in db.list_categories(conn)}


def rollup_day(conn, date: str) -> list[CategoryTotal]:
    """Per-category work/idle totals for the local day `date`.

    Categories are looked up by joining db.list_categories for name + is_work.
    Uncategorized segments (category_id None / unknown) bucket under
    category_id None with name "Uncategorized". Sorted by descending
    work_seconds then name for stable, useful ordering.
    """
    from . import db

    start, end = _day_bounds(date)
    cats = _category_index(conn)

    # keyed by category_id (None allowed); value = [work, idle, active]
    totals: dict = {}
    for seg in db.query_segments(conn, start, end):
        dur = _clipped_duration(seg, start, end)
        if dur <= 0:
            continue
        cid = seg.category_id if seg.category_id in cats else None
        bucket = totals.setdefault(cid, [0.0, 0.0, 0.0])
        if seg.is_idle:
            bucket[1] += dur
        else:
            bucket[2] += dur                       # active time in this category
            _name, is_work = cats.get(cid, ("Uncategorized", False))
            if is_work:
                bucket[0] += dur                   # counts toward work hours

    out = []
    for cid, (work, idle, active) in totals.items():
        name = cats[cid][0] if cid in cats else "Uncategorized"
        out.append(CategoryTotal(category_id=cid, category_name=name,
                                 work_seconds=int(round(work)),
                                 idle_seconds=int(round(idle)),
                                 active_seconds=int(round(active))))
    out.sort(key=lambda t: (-t.active_seconds, t.category_name))
    return out


def app_totals(conn, date: str) -> list[AppTotal]:
    """Per-app active (non-idle) seconds for the local day `date`.

    Idle segments are excluded — this answers "where did my active time go?".
    Segments with no app_name bucket under "Unknown". Sorted by descending
    seconds then name.
    """
    from . import db

    start, end = _day_bounds(date)
    totals: dict = {}
    for seg in db.query_segments(conn, start, end):
        if seg.is_idle:
            continue
        dur = _clipped_duration(seg, start, end)
        if dur <= 0:
            continue
        name = seg.app_name or "Unknown"
        totals[name] = totals.get(name, 0.0) + dur

    out = [AppTotal(app_name=name, seconds=int(round(secs)))
           for name, secs in totals.items()]
    out.sort(key=lambda t: (-t.seconds, t.app_name))
    return out


def work_seconds_for(conn, date: str) -> int:
    """Total work seconds for the local day = sum of non-idle time in work
    categories, clipped to the day."""
    return sum(t.work_seconds for t in rollup_day(conn, date))


def rebuild_rollup(conn, date: str) -> None:
    """Recompute and persist the daily_rollup cache for `date`.

    Clears existing rows for the date, then writes one row per
    (category_id, app_name) pair with its work/idle split. Reconstructs the
    same (category, app) grain that query_rollup exposes so the dashboard can
    sum either axis without re-reading raw segments.
    """
    from . import db

    start, end = _day_bounds(date)
    cats = _category_index(conn)

    # keyed by (category_id, app_name); value = [work, idle]
    grid: dict = {}
    for seg in db.query_segments(conn, start, end):
        dur = _clipped_duration(seg, start, end)
        if dur <= 0:
            continue
        cid = seg.category_id if seg.category_id in cats else None
        app = seg.app_name  # None allowed; db maps to '' sentinel
        bucket = grid.setdefault((cid, app), [0.0, 0.0])
        if seg.is_idle:
            bucket[1] += dur
        else:
            is_work = cats.get(cid, ("Uncategorized", False))[1]
            if is_work:
                bucket[0] += dur

    db.clear_rollup(conn, date)
    for (cid, app), (work, idle) in grid.items():
        db.upsert_rollup(conn, date, cid, app,
                         int(round(work)), int(round(idle)))


# --- richer metrics for the dashboard --------------------------------------
def hourly_active(conn, date: str) -> list[int]:
    """Active (non-idle) seconds bucketed into 24 local hours [0..23].

    A segment spanning hour boundaries is split across the hours it touches,
    so the buckets sum to the day's total active time.
    """
    from . import db

    start, end = _day_bounds(date)
    buckets = [0.0] * 24
    for seg in db.query_segments(conn, start, end):
        if seg.is_idle:
            continue
        lo = max(seg.start_ts, start)
        hi = min(seg.end_ts, end)
        t = lo
        while t < hi:
            h = min(23, max(0, int((t - start) // 3600)))
            hour_end = start + (h + 1) * 3600
            seg_end = min(hi, hour_end)
            buckets[h] += seg_end - t
            t = seg_end
    return [int(round(b)) for b in buckets]


def day_summary(conn, date: str) -> dict:
    """Headline metrics for one local day.

    Keys: active_sec, work_sec, idle_sec, first_min, last_min,
    longest_focus_sec (longest uninterrupted non-idle stretch),
    longest_focus_app, switches (app changes between active segments),
    distinct_apps, peak_hour, top_app.
    """
    from . import db

    start, end = _day_bounds(date)
    cats = {c.id: c.is_work for c in db.list_categories(conn)}
    segs = sorted(db.query_segments(conn, start, end), key=lambda s: s.start_ts)

    active = work = idle = 0.0
    first = last = None
    apps: dict = {}
    switches = 0
    prev_app = object()          # sentinel: never equals a real app name
    run_start = run_end = None   # current uninterrupted active stretch
    longest = 0.0
    longest_app = None

    for s in segs:
        lo = max(s.start_ts, start)
        hi = min(s.end_ts, end)
        dur = hi - lo
        if dur <= 0:
            continue
        if s.is_idle:
            idle += dur
            prev_app = object()  # idle breaks the switch chain
            run_start = run_end = None
            continue
        active += dur
        first = lo if first is None else min(first, lo)
        last = hi if last is None else max(last, hi)
        if s.app_name:
            apps[s.app_name] = apps.get(s.app_name, 0.0) + dur
        if cats.get(s.category_id, False):
            work += dur
        if s.app_name != prev_app:
            switches += 1
            prev_app = s.app_name
        # merge contiguous active segments (<=2s gap) into one focus run
        if run_end is not None and lo <= run_end + 2:
            run_end = max(run_end, hi)
        else:
            run_start, run_end = lo, hi
        if run_end - run_start > longest:
            longest = run_end - run_start
            longest_app = s.app_name

    hourly = hourly_active(conn, date)
    peak_hour = max(range(24), key=lambda h: hourly[h]) if any(hourly) else None
    top_app = max(apps, key=apps.get) if apps else None

    return {
        "active_sec": int(round(active)),
        "work_sec": int(round(work)),
        "idle_sec": int(round(idle)),
        "first_min": None if first is None else int((first - start) // 60),
        "last_min": None if last is None else int((last - start) // 60),
        "longest_focus_sec": int(round(longest)),
        "longest_focus_app": longest_app,
        "switches": switches,
        "distinct_apps": len(apps),
        "peak_hour": peak_hour,
        "top_app": top_app,
    }


def range_summary(conn, end_date: str, days: int = 7) -> dict:
    """Per-day summaries + a week×hour grid ending on `end_date` (inclusive)."""
    end = datetime.strptime(end_date, "%Y-%m-%d")
    day_rows = []
    app_tot: dict = {}
    for i in range(days - 1, -1, -1):
        d = (end - timedelta(days=i)).strftime("%Y-%m-%d")
        s = day_summary(conn, d)
        day_rows.append({
            "date": d,
            "active_sec": s["active_sec"],
            "work_sec": s["work_sec"],
            "idle_sec": s["idle_sec"],
            "by_hour": hourly_active(conn, d),
            "top_app": s["top_app"],
        })
        for a in app_totals(conn, d):
            app_tot[a.app_name] = app_tot.get(a.app_name, 0) + a.seconds

    top_apps = [{"app": name, "seconds": secs} for name, secs in
                sorted(app_tot.items(), key=lambda kv: -kv[1])[:8]]

    active_total = sum(r["active_sec"] for r in day_rows)
    work_total = sum(r["work_sec"] for r in day_rows)
    tracked_days = [r for r in day_rows if r["active_sec"] > 0] or day_rows
    busiest = max(day_rows, key=lambda r: r["active_sec"])
    # most active hour across the whole range
    hour_tot = [0] * 24
    for r in day_rows:
        for h in range(24):
            hour_tot[h] += r["by_hour"][h]
    peak_hour = max(range(24), key=lambda h: hour_tot[h]) if any(hour_tot) else None

    return {
        "days": day_rows,
        "active_total_sec": active_total,
        "work_total_sec": work_total,
        "avg_active_sec": int(round(active_total / max(1, len(tracked_days)))),
        "busiest_date": busiest["date"],
        "busiest_active_sec": busiest["active_sec"],
        "peak_hour": peak_hour,
        "top_apps": top_apps,
    }


def _is_claude(seg) -> bool:
    """True if a segment is Claude usage — the Claude app or a claude.ai tab."""
    return ("claude" in (seg.app_name or "").lower()
            or "claude.ai" in (seg.url or "").lower())


def claude_usage(conn, end_date: str, days: int = 7) -> dict:
    """Claude engagement: time in the Claude app + claude.ai, for `end_date`
    (sessions + share of that day's active time) and per-day over `days`."""
    from . import db

    start, end = _day_bounds(end_date)
    day_segs = sorted(
        (s for s in db.query_segments(conn, start, end)
         if not s.is_idle and _is_claude(s)),
        key=lambda s: s.start_ts)

    today_sec = sum(_clipped_duration(s, start, end) for s in day_segs)

    sessions = 0
    prev_end = None
    for s in day_segs:
        lo = max(s.start_ts, start)
        if prev_end is None or lo - prev_end > 300:   # >5 min gap = new session
            sessions += 1
        prev_end = max(prev_end or 0.0, min(s.end_ts, end))

    day_active = sum(_clipped_duration(s, start, end)
                     for s in db.query_segments(conn, start, end) if not s.is_idle)
    share = (today_sec / day_active) if day_active else 0.0

    e = datetime.strptime(end_date, "%Y-%m-%d")
    week = []
    for i in range(days - 1, -1, -1):
        d = (e - timedelta(days=i)).strftime("%Y-%m-%d")
        st, en = _day_bounds(d)
        sec = sum(_clipped_duration(s, st, en)
                  for s in db.query_segments(conn, st, en)
                  if not s.is_idle and _is_claude(s))
        week.append({"date": d, "sec": int(round(sec))})
    week_total = sum(w["sec"] for w in week)

    return {
        "today_sec": int(round(today_sec)),
        "today_sessions": sessions,
        "today_share": round(share, 3),
        "week": week,
        "week_total_sec": week_total,
        "avg_sec": int(round(week_total / days)),
    }

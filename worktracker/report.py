"""Daily summary reporting + best-effort macOS notification (INTERFACES.md).

`daily_summary(conn, date)` renders a plain-text summary of a day's tracked
work: total worked time, the top categories and apps, and the current goal
streak. `notify(date)` posts that day's headline as a macOS notification when
`rumps` is importable, and is a harmless no-op otherwise (e.g. on Linux).

`worktracker.aggregate` and `worktracker.stats` are imported *inside* the
functions rather than at module top level: those modules are built in parallel,
and deferring the import keeps this module importable (and testable) regardless
of their state, while letting tests monkeypatch their functions cleanly.
"""
from __future__ import annotations

from typing import Optional


def _fmt_hm(seconds: float) -> str:
    """Format a duration in seconds as a compact ``Hh Mm`` string."""
    total = int(max(0, seconds))
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    return f"{hours}h {minutes}m"


def _goal_hours(conn) -> float:
    """Resolve the daily goal in hours, preferring a persisted setting and
    falling back to the config default. Never raises."""
    try:
        from . import db
        raw = db.get_setting(conn, "daily_goal_hours", None)
        if raw is not None:
            return float(raw)
    except Exception:
        pass
    try:
        from .config import load_config
        return float(load_config().daily_goal_hours)
    except Exception:
        return 6.0


def daily_summary(conn, date: str) -> str:
    """Return a plain-text summary of tracked work for ``date`` ('YYYY-MM-DD').

    Includes the total worked time, the top work categories and apps for the
    day, and the current goal streak. Imports the aggregate/stats helpers
    lazily for parallel-build safety.
    """
    from . import aggregate, stats

    goal_hours = _goal_hours(conn)

    total_seconds = aggregate.work_seconds_for(conn, date)
    categories = aggregate.rollup_day(conn, date)
    apps = aggregate.app_totals(conn, date)
    streak = stats.current_streak(conn, goal_hours)

    lines = [
        f"Work Tracker — {date}",
        f"Total worked: {_fmt_hm(total_seconds)} ({total_seconds // 60} min)",
    ]

    # Top categories by work time (work categories only, descending).
    work_cats = [c for c in categories if getattr(c, "work_seconds", 0) > 0]
    work_cats.sort(key=lambda c: c.work_seconds, reverse=True)
    if work_cats:
        lines.append("Top categories:")
        for c in work_cats[:3]:
            lines.append(f"  - {c.category_name}: {_fmt_hm(c.work_seconds)}")

    # Top apps by time, descending.
    top_apps = [a for a in apps if getattr(a, "seconds", 0) > 0]
    top_apps.sort(key=lambda a: a.seconds, reverse=True)
    if top_apps:
        lines.append("Top apps:")
        for a in top_apps[:3]:
            lines.append(f"  - {a.app_name}: {_fmt_hm(a.seconds)}")

    day_word = "day" if streak == 1 else "days"
    lines.append(f"Streak: {streak} {day_word}")

    return "\n".join(lines)


def notify(date: str) -> None:
    """Best-effort macOS notification with ``date``'s headline.

    Posts via ``rumps.notification`` when rumps is importable; otherwise (e.g.
    on Linux, or with no DB available) it silently no-ops. Never raises.
    """
    try:
        import rumps
    except Exception:
        return

    message: Optional[str] = None
    try:
        from . import db
        conn = db.connect()
        try:
            total = _summary_headline(conn, date)
        finally:
            conn.close()
        message = total
    except Exception:
        message = None

    if message is None:
        message = f"Daily summary for {date}"

    try:
        rumps.notification("Work Tracker", date, message)
    except Exception:
        # Notification posting can fail outside an app run loop; stay silent.
        return


def _summary_headline(conn, date: str) -> str:
    """One-line headline (total worked + streak) used by `notify`. Lazy import
    of aggregate/stats keeps parallel-build safety."""
    from . import aggregate, stats

    goal_hours = _goal_hours(conn)
    total = aggregate.work_seconds_for(conn, date)
    streak = stats.current_streak(conn, goal_hours)
    day_word = "day" if streak == 1 else "days"
    return f"You worked {_fmt_hm(total)} today. Streak: {streak} {day_word}."

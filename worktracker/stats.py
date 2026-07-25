"""Goal/streak statistics derived from daily work totals.

Pure-Python logic that sits on top of the aggregator: it asks
``worktracker.aggregate.work_seconds_for`` how many seconds of *work* were
recorded on a given local day and turns that into a consecutive-day streak and
a fractional progress toward the daily goal.

`work_seconds_for` is imported lazily *inside* each function (not at module
top level) so this module imports cleanly even while `aggregate.py` is still
being built in parallel, and so tests can monkeypatch
``worktracker.aggregate.work_seconds_for`` before it is looked up.
"""
from __future__ import annotations

import datetime as _dt
import sqlite3

# A defensive upper bound so a misconfigured goal (e.g. 0 work ever required)
# can never spin the streak walk forever.
_MAX_STREAK_DAYS = 366 * 50


def current_streak(conn: sqlite3.Connection, goal_hours: float) -> int:
    """Number of consecutive days, ending *today* (local), on which the worked
    time met or exceeded ``goal_hours``.

    The walk starts at today and steps backward one calendar day at a time,
    stopping at the first day whose work hours fall below the goal. If today
    itself is below goal the streak is ``0``.
    """
    from worktracker.aggregate import work_seconds_for  # lazy: parallel safety

    goal_seconds = goal_hours * 3600.0
    day = _dt.date.today()
    streak = 0
    for _ in range(_MAX_STREAK_DAYS):
        worked = work_seconds_for(conn, day.isoformat())
        if worked >= goal_seconds:
            streak += 1
            day -= _dt.timedelta(days=1)
        else:
            break
    return streak


def goal_progress(conn: sqlite3.Connection, date: str, goal_hours: float) -> float:
    """Fraction of the daily goal met on ``date`` (local 'YYYY-MM-DD').

    Returns ``work_seconds_for(date) / (goal_hours * 3600)``, clamped to be
    ``>= 0``. The result can exceed ``1.0`` when the goal is surpassed. A
    non-positive ``goal_hours`` yields ``0.0`` (no goal => no meaningful
    fraction, and we never divide by zero).
    """
    from worktracker.aggregate import work_seconds_for  # lazy: parallel safety

    goal_seconds = goal_hours * 3600.0
    if goal_seconds <= 0:
        return 0.0
    worked = work_seconds_for(conn, date)
    progress = worked / goal_seconds
    return progress if progress > 0 else 0.0

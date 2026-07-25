"""Tests for worktracker.stats (current_streak, goal_progress).

These are pure-logic tests. They do not depend on the real aggregator: a fake
`worktracker.aggregate` module is installed in sys.modules with a controllable
``work_seconds_for`` that maps a local 'YYYY-MM-DD' date to a worked-seconds
count. (conftest.py is shared and must not be edited, so this local fixture
lives here.) The streak/progress dates are computed relative to the real
``datetime.date.today()`` so the tests stay correct on any day they run.
"""
from __future__ import annotations

import datetime as dt
import sys
import types

import pytest

from worktracker import stats

HOUR = 3600


@pytest.fixture
def fake_aggregate(monkeypatch):
    """Install a fake `worktracker.aggregate` whose work_seconds_for reads from
    a dict {date_str: seconds}. Returns the dict so each test can populate it.

    A missing date returns 0 (matching how the real aggregator reports a day
    with no recorded work)."""
    mapping: dict[str, int] = {}
    mod = types.ModuleType("worktracker.aggregate")

    def work_seconds_for(conn, date):  # signature mirrors the real contract
        return mapping.get(date, 0)

    mod.work_seconds_for = work_seconds_for
    monkeypatch.setitem(sys.modules, "worktracker.aggregate", mod)
    return mapping


def _day(offset: int) -> str:
    """Local 'YYYY-MM-DD' for `offset` days before today (0 == today)."""
    return (dt.date.today() - dt.timedelta(days=offset)).isoformat()


# --- current_streak --------------------------------------------------------

def test_streak_counts_consecutive_days_meeting_goal(fake_aggregate):
    # today, yesterday, day-before all at/above 6h; the 4th day back is short.
    fake_aggregate[_day(0)] = 7 * HOUR
    fake_aggregate[_day(1)] = 6 * HOUR          # exactly the goal counts
    fake_aggregate[_day(2)] = 8 * HOUR
    fake_aggregate[_day(3)] = 5 * HOUR          # breaks the streak
    fake_aggregate[_day(4)] = 9 * HOUR          # further back, irrelevant
    assert stats.current_streak(None, goal_hours=6.0) == 3


def test_streak_zero_when_today_below_goal(fake_aggregate):
    fake_aggregate[_day(0)] = 2 * HOUR
    fake_aggregate[_day(1)] = 8 * HOUR          # great yesterday, but today fails
    assert stats.current_streak(None, goal_hours=6.0) == 0


def test_streak_zero_when_no_data(fake_aggregate):
    # empty mapping => every day reports 0 seconds
    assert stats.current_streak(None, goal_hours=6.0) == 0


def test_streak_stops_at_first_gap(fake_aggregate):
    fake_aggregate[_day(0)] = 6 * HOUR
    # _day(1) missing -> 0 seconds -> streak stops at 1
    fake_aggregate[_day(2)] = 6 * HOUR
    assert stats.current_streak(None, goal_hours=6.0) == 1


def test_streak_exact_boundary_with_seconds(fake_aggregate):
    goal = 6.0
    goal_seconds = int(goal * HOUR)
    fake_aggregate[_day(0)] = goal_seconds       # exactly meets -> counts
    fake_aggregate[_day(1)] = goal_seconds - 1   # one second short -> breaks
    assert stats.current_streak(None, goal_hours=goal) == 1


# --- goal_progress ---------------------------------------------------------

def test_progress_partial_day(fake_aggregate):
    fake_aggregate[_day(0)] = 3 * HOUR
    assert stats.goal_progress(None, _day(0), goal_hours=6.0) == pytest.approx(0.5)


def test_progress_can_exceed_one(fake_aggregate):
    fake_aggregate[_day(0)] = 9 * HOUR
    assert stats.goal_progress(None, _day(0), goal_hours=6.0) == pytest.approx(1.5)


def test_progress_zero_for_empty_day(fake_aggregate):
    assert stats.goal_progress(None, _day(0), goal_hours=6.0) == 0.0


def test_progress_clamped_non_negative(fake_aggregate):
    # Defensive: a negative seconds reading must not produce negative progress.
    fake_aggregate[_day(0)] = -100
    assert stats.goal_progress(None, _day(0), goal_hours=6.0) == 0.0


def test_progress_zero_goal_returns_zero_not_error(fake_aggregate):
    fake_aggregate[_day(0)] = 5 * HOUR
    # goal_hours == 0 must not raise ZeroDivisionError
    assert stats.goal_progress(None, _day(0), goal_hours=0.0) == 0.0


def test_progress_uses_requested_date(fake_aggregate):
    # progress reads the date you pass, not today.
    fake_aggregate[_day(0)] = 6 * HOUR
    fake_aggregate[_day(1)] = 3 * HOUR
    assert stats.goal_progress(None, _day(1), goal_hours=6.0) == pytest.approx(0.5)


# --- integration with the real aggregator (only if it exists) --------------

def test_real_aggregator_if_present(conn):
    """If worktracker.aggregate is importable for real, seed a segment and check
    progress lines up with work_seconds_for. Skipped while aggregate.py is still
    being built in parallel."""
    try:
        from worktracker import aggregate as real_aggregate
    except Exception:
        pytest.skip("worktracker.aggregate not implemented yet")

    from worktracker import db
    from worktracker.models import Segment

    today = dt.date.today().isoformat()
    # Build a 1-hour non-idle work segment that sits inside 'today' (local).
    start = dt.datetime.combine(dt.date.today(), dt.time(12, 0)).timestamp()
    db.insert_segment(conn, Segment(start_ts=start, end_ts=start + HOUR,
                                    app_name="Editor", is_idle=False))

    worked = real_aggregate.work_seconds_for(conn, today)
    if worked <= 0:
        pytest.skip("aggregator reported no work for the seeded day")

    expected = max(0.0, worked / (6.0 * HOUR))
    assert stats.goal_progress(conn, today, goal_hours=6.0) == pytest.approx(expected)

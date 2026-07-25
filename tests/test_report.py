"""Tests for worktracker/report.py.

`report.daily_summary` / `report.notify` import `worktracker.aggregate` and
`worktracker.stats` lazily (inside the functions) for parallel-build safety.
Those modules may not exist yet while this is built, so each test installs a
fake module into `sys.modules` with canned return values, then asserts the
rendered summary contains the expected numbers. We also assert `notify()`
no-ops when `rumps` is not importable.

Fakes are defined here (not in conftest.py) per AGENTS.md — parallel agents
share conftest, so this file owns its own stand-ins.
"""
from __future__ import annotations

import sys
import types

import pytest

from worktracker import report
from worktracker.models import AppTotal, CategoryTotal


def _install_fakes(monkeypatch, *, total, categories, apps, streak,
                   goal_capture=None):
    """Install fake worktracker.aggregate / worktracker.stats modules whose
    functions return the supplied canned values. Returns nothing; the patch is
    undone automatically by monkeypatch teardown."""
    # Patch functions on the REAL modules (they exist post-integration). report
    # reaches them via the package attribute, so swapping sys.modules wholesale
    # would be bypassed; setattr is also auto-restored by monkeypatch.
    from worktracker import aggregate as agg
    from worktracker import stats as st

    monkeypatch.setattr(agg, "work_seconds_for", lambda conn, date: total)
    monkeypatch.setattr(agg, "rollup_day", lambda conn, date: list(categories))
    monkeypatch.setattr(agg, "app_totals", lambda conn, date: list(apps))

    def _streak(conn, goal_hours):
        if goal_capture is not None:
            goal_capture["goal_hours"] = goal_hours
        return streak

    monkeypatch.setattr(st, "current_streak", _streak)
    monkeypatch.setattr(st, "goal_progress", lambda conn, date, goal_hours: 0.5)


def test_daily_summary_contains_total_and_streak(monkeypatch):
    _install_fakes(
        monkeypatch,
        total=6 * 3600 + 12 * 60,  # 6h 12m  == 372 min
        categories=[
            CategoryTotal(1, "Deep work", work_seconds=4 * 3600),
            CategoryTotal(2, "Comms", work_seconds=2 * 3600),
        ],
        apps=[AppTotal("Code", 3 * 3600), AppTotal("Chrome", 2 * 3600)],
        streak=5,
    )
    out = report.daily_summary(object(), "2026-06-30")

    assert "2026-06-30" in out
    assert "6h 12m" in out          # total worked, H/M form
    assert "372 min" in out         # total worked, minutes form
    assert "Streak: 5 days" in out


def test_daily_summary_lists_top_categories_and_apps(monkeypatch):
    _install_fakes(
        monkeypatch,
        total=5 * 3600,
        categories=[
            CategoryTotal(1, "Deep work", work_seconds=3 * 3600),
            CategoryTotal(2, "Comms", work_seconds=2 * 3600),
            # zero-second / non-work category should be filtered out
            CategoryTotal(3, "Idle", work_seconds=0, idle_seconds=900),
        ],
        apps=[
            AppTotal("VS Code", 3 * 3600),
            AppTotal("Slack", 2 * 3600),
            AppTotal("Empty", 0),
        ],
        streak=1,
    )
    out = report.daily_summary(object(), "2026-06-30")

    assert "Deep work" in out
    assert "Comms" in out
    assert "VS Code" in out
    assert "Slack" in out
    # filtered: zero-time entries are not listed
    assert "Idle" not in out
    assert "Empty" not in out
    # singular streak wording
    assert "Streak: 1 day" in out


def test_daily_summary_top_categories_capped_at_three(monkeypatch):
    cats = [
        CategoryTotal(i, f"Cat{i}", work_seconds=(10 - i) * 3600)
        for i in range(1, 6)
    ]
    _install_fakes(
        monkeypatch,
        total=30 * 3600,
        categories=cats,
        apps=[],
        streak=0,
    )
    out = report.daily_summary(object(), "2026-06-30")

    # Highest three by work_seconds present; the smaller two omitted.
    assert "Cat1" in out and "Cat2" in out and "Cat3" in out
    assert "Cat4" not in out and "Cat5" not in out


def test_daily_summary_handles_empty_day(monkeypatch):
    _install_fakes(
        monkeypatch,
        total=0,
        categories=[],
        apps=[],
        streak=0,
    )
    out = report.daily_summary(object(), "2026-06-30")

    assert "0h 0m" in out
    assert "0 min" in out
    assert "Streak: 0 days" in out


def test_daily_summary_uses_goal_from_setting(monkeypatch):
    """current_streak must be called with a real goal_hours value resolved from
    the persisted setting when present."""
    capture: dict = {}
    _install_fakes(
        monkeypatch,
        total=3600,
        categories=[],
        apps=[],
        streak=2,
        goal_capture=capture,
    )

    # Fake db.get_setting to return a stored goal.
    from worktracker import db as dbmod
    monkeypatch.setattr(dbmod, "get_setting",
                        lambda conn, key, default=None: "7.5"
                        if key == "daily_goal_hours" else default)

    report.daily_summary(object(), "2026-06-30")
    assert capture["goal_hours"] == pytest.approx(7.5)


def test_notify_noops_without_rumps(monkeypatch):
    """With rumps unimportable, notify() must return None without raising."""
    monkeypatch.setitem(sys.modules, "rumps", None)  # force ImportError
    assert report.notify("2026-06-30") is None


def test_notify_posts_when_rumps_present(monkeypatch):
    """When rumps is importable, notify() posts a notification containing the
    date, and swallows any DB error in the headline path."""
    posted = {}

    fake_rumps = types.ModuleType("rumps")

    def _notification(title, subtitle, message):
        posted["title"] = title
        posted["subtitle"] = subtitle
        posted["message"] = message

    fake_rumps.notification = _notification
    monkeypatch.setitem(sys.modules, "rumps", fake_rumps)

    # Make db.connect blow up so we exercise the fallback message path and
    # confirm notify() still posts (best-effort, never raises).
    from worktracker import db as dbmod
    monkeypatch.setattr(dbmod, "connect",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no db")))

    assert report.notify("2026-06-30") is None
    assert posted["title"] == "Work Tracker"
    assert "2026-06-30" in posted["subtitle"]
    assert "2026-06-30" in posted["message"]


def test_notify_posts_real_headline_with_seeded_db(monkeypatch):
    """End-to-end-ish: rumps present + a working db.connect + canned
    aggregate/stats produce a headline with the worked time."""
    posted = {}
    fake_rumps = types.ModuleType("rumps")
    fake_rumps.notification = lambda t, s, m: posted.update(
        title=t, subtitle=s, message=m)
    monkeypatch.setitem(sys.modules, "rumps", fake_rumps)

    _install_fakes(
        monkeypatch,
        total=2 * 3600 + 30 * 60,  # 2h 30m
        categories=[],
        apps=[],
        streak=4,
    )

    # db.connect returns a throwaway object with a no-op close().
    class _FakeConn:
        def close(self):
            pass

    from worktracker import db as dbmod
    monkeypatch.setattr(dbmod, "connect", lambda *a, **k: _FakeConn())
    # No stored setting -> falls back to config default; keep it simple.
    monkeypatch.setattr(dbmod, "get_setting",
                        lambda conn, key, default=None: default)

    assert report.notify("2026-06-30") is None
    assert "2h 30m" in posted["message"]
    assert "Streak: 4 days" in posted["message"]

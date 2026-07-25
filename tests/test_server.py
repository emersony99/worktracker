"""Tests for the local Flask dashboard (`worktracker.dashboard.server`).

We build the app with a ``conn_factory`` over an in-memory DB seeded with a few
categories + segments, then drive it through Flask's test client and assert
every ``/api/*`` endpoint returns *exactly* the JSON shape documented in
INTERFACES.md ("JSON shapes" section), and that ``/`` renders 200.

The data modules (`worktracker.aggregate`, `worktracker.stats`) are imported
*inside* the routes, so the routes look them up lazily. To keep this test
deterministic and independent of those modules' internals — and to satisfy the
brief's "monkeypatch ... to canned values if the real modules are absent" — we
ensure both modules exist in ``sys.modules`` (fabricating a stub if import
fails) and then monkeypatch the specific functions the routes call.
"""
from __future__ import annotations

import importlib
import sqlite3
import sys
import types

import pytest

from worktracker import db as dbmod
from worktracker.dashboard import server
from worktracker.models import Category, Segment


# --- helpers ---------------------------------------------------------------
def _ensure_module(name: str) -> types.ModuleType:
    """Return the real ``worktracker.<name>`` module, or a fresh stub inserted
    into ``sys.modules`` if the real module is absent (parallel build)."""
    full = f"worktracker.{name}"
    try:
        return importlib.import_module(full)
    except Exception:  # pragma: no cover - only when module truly absent
        mod = types.ModuleType(full)
        sys.modules[full] = mod
        # also expose as attribute on the package so ``from .. import name`` works
        import worktracker
        setattr(worktracker, name, mod)
        return mod


class _NoCloseConn:
    """Proxy around a sqlite3 connection whose ``.close()`` is a no-op.

    The server closes the per-request connection it gets from the factory; in
    tests we hand back one shared in-memory connection, so we must keep it
    alive across requests.
    """

    def __init__(self, real: sqlite3.Connection):
        self._real = real

    def close(self):  # swallow — keep the shared in-memory DB alive
        pass

    def __getattr__(self, item):
        return getattr(self._real, item)


@pytest.fixture
def seeded_conn():
    """In-memory DB with schema + a few categories and segments."""
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    dbmod.init_db(c)

    coding = dbmod.insert_category(c, Category(name="Coding", is_work=True,
                                               color="#4caf50"))
    browsing = dbmod.insert_category(c, Category(name="Browsing", is_work=False,
                                                 color="#ff9800"))

    base = 1_700_000_000.0  # arbitrary fixed epoch
    dbmod.insert_segment(c, Segment(start_ts=base, end_ts=base + 1800,
                                    app_bundle_id="com.microsoft.VSCode",
                                    app_name="Code", window_title="main.py",
                                    is_idle=False, category_id=coding))
    dbmod.insert_segment(c, Segment(start_ts=base + 1800, end_ts=base + 2400,
                                    app_bundle_id="com.google.Chrome",
                                    app_name="Chrome", url="news.example",
                                    is_idle=False, category_id=browsing))
    yield c
    c.close()


@pytest.fixture
def client(seeded_conn, monkeypatch):
    """Flask test client backed by the seeded connection, with the aggregate /
    stats functions monkeypatched to canned values."""
    aggregate = _ensure_module("aggregate")
    stats = _ensure_module("stats")

    from worktracker.models import AppTotal, CategoryTotal

    # Canned aggregate outputs (ids must line up with the seeded categories so
    # /api/today can join color/is_work). We read them back from the conn.
    cats = {c.name: c.id for c in dbmod.list_categories(seeded_conn)}

    def fake_rollup_day(conn, date):
        return [
            CategoryTotal(category_id=cats["Coding"], category_name="Coding",
                          work_seconds=1800, idle_seconds=0, active_seconds=1800),
            CategoryTotal(category_id=cats["Browsing"], category_name="Browsing",
                          work_seconds=0, idle_seconds=600),
            # An uncategorized bucket (no matching category row).
            CategoryTotal(category_id=None, category_name="Uncategorized",
                          work_seconds=0, idle_seconds=120),
        ]

    def fake_app_totals(conn, date):
        return [AppTotal(app_name="Code", seconds=1800),
                AppTotal(app_name="Chrome", seconds=600)]

    _week = {}  # date -> work_seconds

    def fake_work_seconds_for(conn, date):
        return _week.get(date, 0)

    monkeypatch.setattr(aggregate, "rollup_day", fake_rollup_day, raising=False)
    monkeypatch.setattr(aggregate, "app_totals", fake_app_totals, raising=False)
    monkeypatch.setattr(aggregate, "work_seconds_for", fake_work_seconds_for,
                        raising=False)

    monkeypatch.setattr(stats, "current_streak", lambda conn, goal: 3,
                        raising=False)
    monkeypatch.setattr(stats, "goal_progress",
                        lambda conn, date, goal: 0.75, raising=False)

    proxy = _NoCloseConn(seeded_conn)
    app = server.create_app(lambda: proxy)
    app.config.update(TESTING=True)
    return app.test_client()


# --- tests -----------------------------------------------------------------
def test_index_renders_200(client):
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # The redesigned template: day ribbon + week view, no chart library.
    assert "<title>Worktracker</title>" in body
    assert 'id="day-ribbon"' in body
    assert 'id="view-week"' in body


def test_api_today_shape(client):
    resp = client.get("/api/today")
    assert resp.status_code == 200
    data = resp.get_json()
    assert isinstance(data, list) and data
    for row in data:
        assert set(row.keys()) == {"category", "seconds", "is_work", "color"}
        assert isinstance(row["category"], str)
        assert isinstance(row["seconds"], int)
        assert isinstance(row["is_work"], bool)
        assert isinstance(row["color"], str)

    by_cat = {r["category"]: r for r in data}
    # is_work/color joined from the categories table.
    assert by_cat["Coding"]["is_work"] is True
    assert by_cat["Coding"]["color"] == "#4caf50"
    assert by_cat["Browsing"]["is_work"] is False
    # seconds is active + idle for the bucket (active time shows for any category).
    assert by_cat["Coding"]["seconds"] == 1800
    assert by_cat["Browsing"]["seconds"] == 600
    # Uncategorized (no category row) degrades to is_work False + default color.
    assert by_cat["Uncategorized"]["is_work"] is False
    assert by_cat["Uncategorized"]["color"].startswith("#")
    assert by_cat["Uncategorized"]["seconds"] == 120


def test_api_day_shape(client):
    resp = client.get("/api/day")
    assert resp.status_code == 200
    d = resp.get_json()
    assert {"date", "summary", "segments", "categories", "apps", "hourly"} <= set(d)
    assert len(d["hourly"]) == 24
    assert "active_sec" in d["summary"] and "switches" in d["summary"]


def test_api_range_shape(client):
    resp = client.get("/api/range?days=7")
    assert resp.status_code == 200
    d = resp.get_json()
    assert len(d["days"]) == 7
    assert {"goal_hours", "days_hit_goal", "top_apps", "avg_active_sec"} <= set(d)
    assert len(d["days"][0]["by_hour"]) == 24


def test_api_claude_shape(client):
    resp = client.get("/api/claude")
    assert resp.status_code == 200
    d = resp.get_json()
    assert {"today_sec", "today_sessions", "today_share",
            "week", "week_total_sec"} <= set(d)
    assert len(d["week"]) == 7


def test_api_apps_shape(client):
    resp = client.get("/api/apps")
    assert resp.status_code == 200
    data = resp.get_json()
    assert isinstance(data, list) and data
    for row in data:
        assert set(row.keys()) == {"app", "seconds"}
        assert isinstance(row["app"], str)
        assert isinstance(row["seconds"], int)
    assert {r["app"] for r in data} == {"Code", "Chrome"}


def test_api_apps_accepts_date_param(client):
    # Routing accepts ?date= without error and still returns the documented shape.
    resp = client.get("/api/apps?date=2026-01-01")
    assert resp.status_code == 200
    data = resp.get_json()
    assert all(set(r.keys()) == {"app", "seconds"} for r in data)


def test_api_week_shape(client, monkeypatch):
    import datetime as _dt

    from worktracker.dashboard import server as srv

    # Pin "today" so we know exactly which 7 dates the route asks for.
    fixed = _dt.date(2026, 6, 30)

    class _FixedDate(_dt.date):
        @classmethod
        def today(cls):
            return fixed

    monkeypatch.setattr(srv._dt, "date", _FixedDate)

    resp = client.get("/api/week")
    assert resp.status_code == 200
    data = resp.get_json()
    assert isinstance(data, list)
    assert len(data) == 7  # a rolling week
    for row in data:
        assert set(row.keys()) == {"date", "work_seconds"}
        assert isinstance(row["date"], str)
        assert isinstance(row["work_seconds"], int)
    # Oldest first, ending today.
    assert data[0]["date"] == "2026-06-24"
    assert data[-1]["date"] == "2026-06-30"


def test_api_streak_shape(client):
    resp = client.get("/api/streak")
    assert resp.status_code == 200
    data = resp.get_json()
    assert set(data.keys()) == {"streak_days", "goal_hours", "today_progress"}
    assert isinstance(data["streak_days"], int)
    assert isinstance(data["goal_hours"], float)
    assert isinstance(data["today_progress"], float)
    assert data["streak_days"] == 3
    assert data["today_progress"] == 0.75

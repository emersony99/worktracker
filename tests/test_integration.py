"""End-to-end integration: exercises the REAL modules together (no fakes),
proving the cross-module seams. Added by the integrator (task 22 QA)."""
from __future__ import annotations

from datetime import datetime, time

from worktracker import aggregate, db, report, stats
from worktracker.categorize import defaults, rules_cli
from worktracker.dashboard import server
from worktracker.models import Segment


def _ts_today(hour, minute=0):
    d = datetime.combine(datetime.now().date(), time(hour, minute))
    return d.timestamp()


def _seed(conn):
    defaults.seed_defaults(conn)
    db.insert_segment(conn, Segment(_ts_today(9), _ts_today(10), "com.x.code",
                                    "Code", "main.py", None, False))      # Coding
    db.insert_segment(conn, Segment(_ts_today(10), _ts_today(11), "com.x.slack",
                                    "Slack", "general", None, False))     # Comms
    db.insert_segment(conn, Segment(_ts_today(11), _ts_today(12), "com.x.chrome",
                                    "Google Chrome", "vid", "youtube.com", False))  # Browsing (non-work)
    db.insert_segment(conn, Segment(_ts_today(12), _ts_today(13), None,
                                    None, None, None, True))              # idle


def test_full_pipeline(conn):
    _seed(conn)
    today = datetime.now().date().isoformat()

    # categorize via the real CLI + engine
    assert rules_cli.main(["recategorize"], conn=conn) == 0

    # aggregate: Coding + Comms are work (2h); Browsing is non-work
    work = aggregate.work_seconds_for(conn, today)
    assert work == 2 * 3600, work
    cats = {c.category_name for c in aggregate.rollup_day(conn, today)}
    assert {"Coding", "Comms", "Browsing"} <= cats
    apps = {a.app_name for a in aggregate.app_totals(conn, today)}
    assert {"Code", "Slack", "Google Chrome"} <= apps

    # stats
    assert stats.goal_progress(conn, today, goal_hours=6.0) > 0
    assert isinstance(stats.current_streak(conn, goal_hours=6.0), int)

    # report
    summary = report.daily_summary(conn, today)
    assert "2h 0m" in summary and "Coding" in summary

    # dashboard: real Flask app. The server closes the conn it gets per request
    # (correct in prod where the factory yields fresh conns); for one shared
    # in-memory conn we hand out a keep-alive proxy whose close() is a no-op.
    class _KeepAlive:
        def __init__(self, c):
            self._c = c

        def __getattr__(self, name):
            return getattr(self._c, name)

        def close(self):
            pass

    app = server.create_app(lambda: _KeepAlive(conn))
    app.config.update(TESTING=True)
    client = app.test_client()
    assert client.get("/").status_code == 200
    today_json = client.get("/api/today").get_json()
    assert any(row["category"] == "Coding" for row in today_json)
    assert client.get("/api/apps").status_code == 200
    assert client.get("/api/week").status_code == 200
    streak_json = client.get("/api/streak").get_json()
    assert "streak_days" in streak_json and "goal_hours" in streak_json

"""Billable-hours view for remote workers: sessions, rounding, invoicing."""
from __future__ import annotations

from datetime import datetime

import pytest

from worktracker import billing, db
from worktracker.models import Category, Segment

# A fixed local day so timestamps are deterministic. 09:00 on this date:
DATE = "2024-03-14"
_MIDNIGHT = datetime.strptime(DATE, "%Y-%m-%d").timestamp()


def _at(hour, minute=0):
    return _MIDNIGHT + hour * 3600 + minute * 60


@pytest.fixture()
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    # Two categories: one billable (work), one not.
    work = db.insert_category(c, Category(name="Coding", is_work=True))
    play = db.insert_category(c, Category(name="Distraction", is_work=False))
    _CATS[id(c)] = (work, play)
    return c


_CATS: dict = {}       # conn id -> (work_category_id, non_work_category_id)


def _seg(conn, start_h, end_h, *, work=True, idle=False, app="Code"):
    """Insert a segment spanning [start_h, end_h) in fractional hours."""
    work_id, play_id = _CATS[id(conn)]
    cid = work_id if work else play_id
    db.insert_segment(conn, Segment(
        start_ts=_at(0) + start_h * 3600, end_ts=_at(0) + end_h * 3600,
        app_name=app, is_idle=idle, category_id=None if idle else cid))


# --- rounding --------------------------------------------------------------
@pytest.mark.parametrize("secs,inc,want", [
    (3600, 0, 3600),          # disabled -> unchanged
    (3600, 15, 3600),         # exactly on the grid
    (3300, 15, 3600),         # 55m -> nearest 15 is 60m
    (3000, 15, 2700),         # 50m -> nearest 15 is 45m
    (60, 6, 0),               # 1m -> 0 at 6-min increments
    (300, 6, 360),            # 5m -> 6m
])
def test_round_seconds(secs, inc, want):
    assert billing.round_seconds(secs, inc) == want


def test_round_half_up_does_not_drop_time_at_the_boundary():
    # 7.5 min with 15-min increments must round UP to 15, not down to 0.
    assert billing.round_seconds(7.5 * 60, 15) == 15 * 60


# --- sessions --------------------------------------------------------------
def test_contiguous_work_is_one_session(conn):
    _seg(conn, 9, 12)
    sessions = billing.work_sessions(conn, DATE, gap_min=5)
    assert len(sessions) == 1
    assert sessions[0].billable_sec == 3 * 3600
    assert sessions[0].start_ts == _at(9)


def test_a_long_gap_splits_sessions(conn):
    _seg(conn, 9, 12)              # morning
    _seg(conn, 13, 17)            # afternoon, 1h lunch gap
    sessions = billing.work_sessions(conn, DATE, gap_min=5)
    assert len(sessions) == 2
    assert sessions[0].billable_sec == 3 * 3600
    assert sessions[1].billable_sec == 4 * 3600


def test_a_short_gap_stays_within_one_session_but_is_not_billed(conn):
    _seg(conn, 9, 10)                       # 1h work
    # 3-minute coffee gap (nothing recorded), then more work
    _seg(conn, 10 + 3 / 60, 11)             # 57m work
    sessions = billing.work_sessions(conn, DATE, gap_min=5)
    assert len(sessions) == 1               # not split by the short gap
    # span is the full ~2h, but billable excludes the 3-min gap
    assert sessions[0].span_sec == pytest.approx(2 * 3600, abs=1)
    assert sessions[0].billable_sec == pytest.approx(2 * 3600 - 3 * 60, abs=1)


def test_idle_and_non_work_time_is_never_billable(conn):
    _seg(conn, 9, 10)                       # billable
    _seg(conn, 10, 11, idle=True)          # away
    _seg(conn, 11, 12, work=False)         # distraction
    sessions = billing.work_sessions(conn, DATE, gap_min=5)
    total = sum(s.billable_sec for s in sessions)
    assert total == 3600                    # only the first hour


def test_now_clips_an_in_progress_session(conn):
    _seg(conn, 9, 17)                       # 8h logged
    # but "now" is 11:30 — only 2.5h has actually happened
    sessions = billing.work_sessions(conn, DATE, gap_min=5, now=_at(11, 30))
    assert sum(s.billable_sec for s in sessions) == pytest.approx(2.5 * 3600, abs=1)


# --- daily billing ---------------------------------------------------------
def test_billable_day_computes_hours_and_amount(conn):
    _seg(conn, 9, 12)
    _seg(conn, 13, 17)
    info = billing.billable_day(conn, DATE, hourly_rate=100.0, round_min=0)
    assert info["billable_hours"] == 7.0
    assert info["amount"] == 700.0
    assert info["session_count"] == 2


def test_daily_rounding_is_applied_to_the_total(conn):
    _seg(conn, 9, 10)                       # 1h
    _seg(conn, 10 + 3 / 60, 11)             # +57m, same session -> 1h57m billable
    info = billing.billable_day(conn, DATE, hourly_rate=60.0, round_min=15)
    # 1h57m -> nearest 15 min is 2h00m
    assert info["billable_sec"] == 2 * 3600
    assert info["billable_hours"] == 2.0
    assert info["amount"] == 120.0


def test_no_rate_still_reports_hours(conn):
    _seg(conn, 9, 12)
    info = billing.billable_day(conn, DATE, hourly_rate=0.0)
    assert info["billable_hours"] == 3.0
    assert info["amount"] == 0.0


# --- timesheet + export ----------------------------------------------------
def test_timesheet_sums_a_range_and_omits_empty_days(conn):
    _seg(conn, 9, 12)                       # 3h on DATE
    sheet = billing.timesheet(conn, "2024-03-13", "2024-03-15",
                              hourly_rate=50.0)
    assert sheet["worked_days"] == 1        # only DATE had work
    assert sheet["total_hours"] == 3.0
    assert sheet["total_amount"] == 150.0
    assert sheet["days"][0]["date"] == DATE


def test_timesheet_handles_reversed_dates(conn):
    _seg(conn, 9, 10)
    a = billing.timesheet(conn, "2024-03-15", "2024-03-13")
    assert a["start_date"] == "2024-03-13"
    assert a["end_date"] == "2024-03-15"


def test_export_csv_has_a_row_per_day_and_a_total(conn, tmp_path):
    _seg(conn, 9, 12)
    out = tmp_path / "invoice.csv"
    billing.export_timesheet_csv(conn, "2024-03-14", "2024-03-14", out,
                                 hourly_rate=80.0)
    text = out.read_text()
    lines = text.strip().splitlines()
    assert lines[0].startswith("Date,Hours,Sessions")
    assert "2024-03-14" in lines[1]
    assert lines[-1].startswith("TOTAL")
    assert "240.00" in lines[-1]            # 3h * 80


# --- API -------------------------------------------------------------------
class _SharedConn:
    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


@pytest.fixture()
def client(conn):
    from worktracker.dashboard.server import create_app
    app = create_app(lambda: _SharedConn(conn))
    app.config["TESTING"] = True
    return app.test_client()


def test_billing_endpoint_returns_a_timesheet(conn, client):
    _seg(conn, 9, 12)
    res = client.get(f"/api/billing?end={DATE}&days=1&rate=90")
    body = res.get_json()
    assert body["total_hours"] == 3.0
    assert body["total_amount"] == 270.0


@pytest.fixture()
def isolated_config(tmp_path, monkeypatch):
    """Redirect config reads/writes to a temp file so the billing-settings
    endpoint never touches the developer's real ~/.worktracker/config.json."""
    from worktracker import config as _config
    path = str(tmp_path / "config.json")
    real_load, real_save = _config.load_config, _config.save_config
    monkeypatch.setattr(_config, "load_config", lambda p=path: real_load(path))
    monkeypatch.setattr(_config, "save_config",
                        lambda cfg, p=path: real_save(cfg, path))
    return path


def test_billing_export_endpoint_downloads_a_csv(conn, client):
    _seg(conn, 9, 12)
    res = client.get(f"/api/billing/export?end={DATE}&days=1&rate=100")
    assert res.status_code == 200
    assert "text/csv" in res.content_type
    assert "attachment" in res.headers["Content-Disposition"]
    body = res.get_data(as_text=True)
    assert "TOTAL" in body
    assert "300.00" in body            # 3h * 100


def test_billing_settings_round_trip(client, isolated_config):
    got = client.post("/api/billing/settings",
                      json={"hourly_rate": 125, "currency": "EUR",
                            "billing_round_min": 15}).get_json()
    assert got["hourly_rate"] == 125.0
    assert got["currency"] == "EUR"
    assert got["billing_round_min"] == 15
    # persisted and re-read
    assert client.get("/api/billing/settings").get_json()["hourly_rate"] == 125.0

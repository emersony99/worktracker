"""Tests for worktracker.privacy: export, wipe, and URL minimization.

Uses the in-memory ``conn`` fixture (conftest.py) and pytest's ``tmp_path``.
Pure-logic — runs anywhere.
"""
import csv
import json

from worktracker import db, privacy
from worktracker.models import Category, Rule, Segment


def _seed_segments(conn):
    """Insert a couple of segments and return their ids."""
    s1 = db.insert_segment(conn, Segment(
        start_ts=100.0, end_ts=160.0, app_bundle_id="com.apple.Safari",
        app_name="Safari", window_title="Docs", url="x.com", is_idle=False))
    s2 = db.insert_segment(conn, Segment(
        start_ts=200.0, end_ts=275.0, app_bundle_id="com.microsoft.VSCode",
        app_name="Code", window_title="privacy.py", url=None, is_idle=False))
    return s1, s2


def test_export_csv_contents(conn, tmp_path):
    _seed_segments(conn)
    out = tmp_path / "segments.csv"
    privacy.export_csv(conn, str(out))

    assert out.exists()
    with open(out, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))

    assert len(rows) == 2
    # Header carries every segment column.
    assert "app_name" in rows[0] and "start_ts" in rows[0] and "url" in rows[0]
    # Ordered by start_ts.
    assert rows[0]["app_name"] == "Safari"
    assert rows[0]["url"] == "x.com"
    assert rows[0]["start_ts"] == "100.0"
    assert rows[1]["app_name"] == "Code"


def test_export_json_contents(conn, tmp_path):
    _seed_segments(conn)
    out = tmp_path / "segments.json"
    privacy.export_json(conn, str(out))

    assert out.exists()
    data = json.loads(out.read_text(encoding="utf-8"))

    assert isinstance(data, list) and len(data) == 2
    assert data[0]["app_name"] == "Safari"
    assert data[0]["url"] == "x.com"
    assert data[0]["start_ts"] == 100.0
    assert data[1]["app_name"] == "Code"
    assert data[1]["url"] is None


def test_wipe_clears_segments_and_rollup_but_keeps_config(conn):
    _seed_segments(conn)
    cid = db.insert_category(conn, Category(name="Coding", is_work=True,
                                            color="#22aa55"))
    rid = db.insert_rule(conn, Rule(match_type="app", pattern="Code",
                                    category_id=cid, priority=10))
    db.upsert_rollup(conn, "2026-06-30", cid, "Code", 120, 0)

    # Sanity: data present before wipe.
    assert db.query_segments(conn, 0, 10_000)
    assert db.query_rollup(conn, "2026-06-30")

    privacy.wipe(conn)

    # Activity gone...
    assert db.query_segments(conn, 0, 10_000) == []
    assert db.query_rollup(conn, "2026-06-30") == []
    # ...but configuration survives.
    assert db.get_category_by_name(conn, "Coding").id == cid
    rules = db.list_rules(conn)
    assert len(rules) == 1 and rules[0].id == rid


def test_domain_only():
    assert privacy.domain_only("https://x.com/a?b") == "x.com"
    assert privacy.domain_only("http://sub.example.com:8080/path") == "sub.example.com"
    assert privacy.domain_only("x.com/a") == "x.com"  # no scheme
    assert privacy.domain_only(None) == ""
    assert privacy.domain_only("") == ""

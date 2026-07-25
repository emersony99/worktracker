"""Validates the base DAL so agents build on a known-good foundation."""
from worktracker import db
from worktracker.models import Category, Rule, Segment


def test_init_and_segment_roundtrip(conn):
    seg = Segment(start_ts=100.0, end_ts=160.0, app_bundle_id="com.apple.Safari",
                  app_name="Safari", window_title="Docs", url="example.com",
                  is_idle=False)
    sid = db.insert_segment(conn, seg)
    assert sid > 0
    got = db.query_segments(conn, 0, 1000)
    assert len(got) == 1
    assert got[0].app_name == "Safari"
    assert got[0].duration == 60.0


def test_category_and_rule(conn):
    cid = db.insert_category(conn, Category(name="Coding", is_work=True,
                                            color="#22aa55"))
    assert db.get_category_by_name(conn, "Coding").id == cid
    rid = db.insert_rule(conn, Rule(match_type="app", pattern="Code",
                                    category_id=cid, priority=10))
    rules = db.list_rules(conn)
    assert rules[0].id == rid and rules[0].priority == 10
    db.delete_rule(conn, rid)
    assert db.list_rules(conn) == []


def test_segment_category_update(conn):
    cid = db.insert_category(conn, Category(name="Comms"))
    sid = db.insert_segment(conn, Segment(start_ts=1, end_ts=2, app_name="Slack"))
    db.update_segment_category(conn, sid, cid)
    assert db.query_segments(conn, 0, 10)[0].category_id == cid


def test_rollup_upsert_and_settings(conn):
    db.upsert_rollup(conn, "2026-06-30", None, "Safari", 120, 30)
    db.upsert_rollup(conn, "2026-06-30", None, "Safari", 200, 30)  # update
    rows = db.query_rollup(conn, "2026-06-30")
    assert len(rows) == 1 and rows[0]["work_seconds"] == 200
    db.set_setting(conn, "k", "v")
    assert db.get_setting(conn, "k") == "v"
    assert db.get_setting(conn, "missing", "def") == "def"

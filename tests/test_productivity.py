"""Tests for website productivity classification."""
from worktracker import db
from worktracker.categorize import defaults, engine, productivity
from worktracker.models import Segment


def test_seed_creates_categories_and_url_rules(conn):
    productivity.seed(conn)
    assert db.get_category_by_name(conn, "Focus").is_work is True
    assert db.get_category_by_name(conn, "Distraction").is_work is False
    url_rules = [r for r in db.list_rules(conn) if r.match_type == "url"]
    assert any(r.pattern == "youtube.com" for r in url_rules)
    assert all(r.priority == 20 for r in url_rules)  # beats app->Browsing (100)


def test_seed_is_idempotent(conn):
    productivity.seed(conn)
    n = len(db.list_rules(conn))
    productivity.seed(conn)
    assert len(db.list_rules(conn)) == n


def test_url_rules_classify_sites(conn):
    defaults.seed_defaults(conn)
    productivity.seed(conn)
    rules, cats = db.list_rules(conn), db.list_categories(conn)
    distraction = db.get_category_by_name(conn, "Distraction").id
    coding = db.get_category_by_name(conn, "Coding").id

    yt = Segment(start_ts=1, end_ts=2, app_name="Comet", url="www.youtube.com")
    gh = Segment(start_ts=1, end_ts=2, app_name="Comet", url="github.com")
    assert engine.categorize(yt, rules, cats) == distraction
    assert engine.categorize(gh, rules, cats) == coding


def test_seed_applies_palette_colors(conn):
    from worktracker.categorize import palette
    productivity.seed(conn)
    assert db.get_category_by_name(conn, "Focus").color == palette.CATEGORY_COLORS["Focus"]
    assert (db.get_category_by_name(conn, "Distraction").color
            == palette.CATEGORY_COLORS["Distraction"])


def test_palette_apply_overrides_existing_colors(conn):
    from worktracker.categorize import palette
    defaults.seed_defaults(conn)
    b = db.get_category_by_name(conn, "Browsing")
    db.set_category_color(conn, b.id, "#000000")     # scribble a wrong colour
    palette.apply(conn)
    assert (db.get_category_by_name(conn, "Browsing").color
            == palette.CATEGORY_COLORS["Browsing"])


def test_misc_becomes_non_work(conn):
    defaults.seed_defaults(conn)
    assert db.get_category_by_name(conn, "Miscellaneous").is_work is True
    productivity.seed(conn)
    assert db.get_category_by_name(conn, "Miscellaneous").is_work is False


def test_app_and_meeting_rules_classify(conn):
    defaults.seed_defaults(conn)
    productivity.seed(conn)
    rules, cats = db.list_rules(conn), db.list_categories(conn)
    focus = db.get_category_by_name(conn, "Focus").id
    meetings = db.get_category_by_name(conn, "Meetings").id

    notion = Segment(start_ts=1, end_ts=2, app_name="Notion")           # app rule
    zoom = Segment(start_ts=1, end_ts=2, app_name="Comet",
                   url="us06web.zoom.us")                                # url rule
    assert engine.categorize(notion, rules, cats) == focus
    assert engine.categorize(zoom, rules, cats) == meetings

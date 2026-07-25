"""Calibration: mining, ranking, compound rules, and the API round-trip."""
from __future__ import annotations

import json

import pytest

from worktracker import db
from worktracker.categorize import calibrate, defaults, engine
from worktracker.models import Category, Condition, Rule, Segment

DAY = 86400.0
NOW = 1_700_000_000.0


@pytest.fixture()
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    defaults.seed_defaults(c)
    return c


def _seg(conn, *, app="Google Chrome", title=None, url=None, secs=600.0,
         offset=DAY, idle=False, category_id=None):
    """Insert one segment `offset` seconds before NOW."""
    start = NOW - offset
    return db.insert_segment(conn, Segment(
        start_ts=start, end_ts=start + secs, app_name=app, window_title=title,
        url=url, is_idle=idle, category_id=category_id))


# --- domain parsing --------------------------------------------------------
@pytest.mark.parametrize("raw,want", [
    ("https://www.youtube.com/watch?v=x", "youtube.com"),
    ("mail.google.com", "google.com"),
    ("news.ycombinator.com/item", "ycombinator.com"),
    ("localhost:3000", None),
])
def test_domain(raw, want):
    assert calibrate._domain(raw) == want


def test_distinctness_prefers_concentrated_tokens():
    focused = calibrate._distinctness({"jira.com": 900.0})
    spread = calibrate._distinctness({f"d{i}.com": 100.0 for i in range(9)})
    assert focused == pytest.approx(1.0)
    assert spread < 0.2


# --- mining ----------------------------------------------------------------
def test_mines_and_ranks_domains_by_unresolved_time(conn):
    _seg(conn, url="https://youtube.com/watch", secs=3600)
    _seg(conn, url="https://news.ycombinator.com", secs=600)

    cands = calibrate.mine_candidates(conn, now=NOW)
    doms = [c.pattern for c in cands if c.kind == "url"]
    assert doms[:2] == ["youtube.com", "ycombinator.com"]  # ranked by time


def test_idle_and_already_classified_time_is_never_asked_about(conn):
    coding = db.get_category_by_name(conn, "Coding")
    _seg(conn, url="https://idle.example.com", secs=9999, idle=True)
    _seg(conn, url="https://known.example.com", secs=9999,
         category_id=coding.id)

    patterns = {c.pattern for c in calibrate.mine_candidates(conn, now=NOW)}
    assert "idle.example.com" not in patterns
    assert "known.example.com" not in patterns


def test_browser_title_tokens_are_scoped_to_their_app(conn):
    for _ in range(3):
        _seg(conn, app="Google Chrome", title="PROJ-14 Jira board",
             url="https://acme.atlassian.net", secs=1200)

    tok = next(c for c in calibrate.mine_candidates(conn, now=NOW)
               if c.kind == "title" and c.pattern == "jira")
    assert tok.app == "Google Chrome"


def test_non_browser_apps_are_asked_as_app_questions(conn):
    _seg(conn, app="Cursor", title="main.py", url=None, secs=3600)
    cands = calibrate.mine_candidates(conn, now=NOW)
    assert any(c.kind == "app" and c.pattern == "Cursor" for c in cands)


def test_old_and_tiny_signals_are_ignored(conn):
    _seg(conn, url="https://ancient.example.com", secs=9999, offset=60 * DAY)
    _seg(conn, url="https://blip.example.com", secs=5)
    patterns = {c.pattern for c in calibrate.mine_candidates(conn, now=NOW)}
    assert "ancient.example.com" not in patterns
    assert "blip.example.com" not in patterns


# --- applying answers ------------------------------------------------------
def test_url_answer_creates_a_winning_rule_and_reclassifies(conn):
    _seg(conn, url="https://youtube.com/watch", secs=3600)
    cand = next(c for c in calibrate.mine_candidates(conn, now=NOW)
                if c.pattern == "youtube.com")

    calibrate.apply_answer(conn, cand, productive=False)
    changed = calibrate.recategorize(conn, now=NOW)

    assert changed == 1
    distraction = db.get_category_by_name(conn, "Distraction")
    assert not distraction.is_work
    seg = db.query_segments(conn, NOW - 2 * DAY, NOW)[0]
    assert seg.category_id == distraction.id
    # and it must outrank the seeded youtube->Browsing rule
    rule = next(r for r in db.list_rules(conn) if r.source == "calibration")
    assert rule.priority < 50


def test_title_answer_splits_a_browser_without_touching_the_rest(conn):
    work = _seg(conn, app="Google Chrome", title="PROJ-1 Jira board",
                url="https://acme.atlassian.net", secs=1800)
    play = _seg(conn, app="Google Chrome", title="funny cats",
                url="https://youtube.com", secs=1800)

    cand = calibrate.Candidate(kind="title", pattern="jira", label="jira",
                               seconds=0, score=0, app="Google Chrome")
    calibrate.apply_answer(conn, cand, productive=True)
    calibrate.recategorize(conn, now=NOW)

    focus = db.get_category_by_name(conn, "Focus")
    by_id = {s.id: s for s in db.query_segments(conn, NOW - 2 * DAY, NOW)}
    assert by_id[work].category_id == focus.id
    assert by_id[play].category_id != focus.id   # same app, left alone


def test_answered_signals_drop_out_of_the_queue(conn):
    _seg(conn, url="https://youtube.com/watch", secs=3600)
    cand = next(c for c in calibrate.mine_candidates(conn, now=NOW)
                if c.pattern == "youtube.com")

    calibrate.apply_answer(conn, cand, productive=False)
    calibrate.recategorize(conn, now=NOW)

    again = {c.pattern for c in calibrate.mine_candidates(conn, now=NOW)}
    assert "youtube.com" not in again


def test_coverage_tracks_what_has_been_explained(conn):
    _seg(conn, url="https://youtube.com/watch", secs=3600)
    assert calibrate.coverage(conn, now=NOW)["percent"] == 0.0

    cand = next(c for c in calibrate.mine_candidates(conn, now=NOW)
                if c.pattern == "youtube.com")
    calibrate.apply_answer(conn, cand, productive=False)
    calibrate.recategorize(conn, now=NOW)
    assert calibrate.coverage(conn, now=NOW)["percent"] == 100.0


def test_reset_removes_only_calibration_rules(conn):
    seeded = len(db.list_rules(conn))
    cand = calibrate.Candidate(kind="url", pattern="youtube.com",
                               label="youtube.com", seconds=0, score=0)
    calibrate.apply_answer(conn, cand, productive=False)

    assert calibrate.reset(conn) == 1
    assert len(db.list_rules(conn)) == seeded


# --- compound rules in the engine ------------------------------------------
def test_engine_requires_every_condition_to_match():
    rule = Rule(match_type="app", pattern="Chrome", category_id=7, priority=1,
                conditions=[Condition(match_type="title", pattern="jira")])
    cats = [Category(id=9, name="Miscellaneous")]

    hit = Segment(0, 1, app_name="Google Chrome", window_title="PROJ-1 jira")
    miss = Segment(0, 1, app_name="Google Chrome", window_title="cat videos")
    assert engine.categorize(hit, [rule], cats) == 7
    assert engine.categorize(miss, [rule], cats) == 9   # falls through to Misc


def test_engine_supports_negated_conditions():
    rule = Rule(match_type="app", pattern="Chrome", category_id=7, priority=1,
                conditions=[Condition(match_type="url", pattern="youtube",
                                      negate=True)])
    cats = []
    assert engine.categorize(
        Segment(0, 1, app_name="Chrome", url="docs.rs"), [rule], cats) == 7
    assert engine.categorize(
        Segment(0, 1, app_name="Chrome", url="youtube.com"), [rule], cats) is None


def test_rules_round_trip_conditions_through_the_db(conn):
    misc = db.get_category_by_name(conn, "Miscellaneous")
    rule_id = db.insert_rule(conn, Rule(
        match_type="app", pattern="Chrome", category_id=misc.id, priority=3,
        source="calibration",
        conditions=[Condition(match_type="title", pattern="jira")]))

    stored = next(r for r in db.list_rules(conn) if r.id == rule_id)
    assert stored.source == "calibration"
    assert [(c.match_type, c.pattern, c.negate) for c in stored.conditions] \
        == [("title", "jira", False)]

    db.delete_rule(conn, rule_id)
    assert conn.execute("SELECT COUNT(*) FROM rule_conditions").fetchone()[0] == 0


# --- API -------------------------------------------------------------------
@pytest.fixture()
def client(conn):
    from worktracker.dashboard.server import create_app
    app = create_app(lambda: conn)
    app.config["TESTING"] = True
    return app.test_client()


def _recent(conn, **kw):
    """Insert a segment relative to the real clock — the HTTP routes call
    mine_candidates() without a `now` override, so fixed timestamps would fall
    outside the 14-day mining window."""
    import time
    kw.setdefault("secs", 3600)
    start = time.time() - 600 - kw.pop("secs")
    return db.insert_segment(conn, Segment(
        start_ts=start, end_ts=start + 3600, app_name="Google Chrome", **kw))


def test_questions_endpoint_returns_ranked_candidates(conn, client):
    _recent(conn, url="https://youtube.com/watch")
    body = client.get("/api/calibrate/questions").get_json()
    assert body["coverage"]["percent"] == 0.0
    assert body["questions"][0]["pattern"] == "youtube.com"
    assert body["questions"][0]["seconds"] == 3600


def test_answer_endpoint_writes_a_rule_and_reports_progress(conn, client):
    _recent(conn, url="https://youtube.com/watch")
    res = client.post("/api/calibrate/answer", json={
        "kind": "url", "pattern": "youtube.com", "verdict": "distracting"})
    body = res.get_json()
    assert body["changed"] == 1
    assert body["coverage"]["percent"] == 100.0


def test_answer_endpoint_validates_input(client):
    assert client.post("/api/calibrate/answer",
                       json={"kind": "bogus", "pattern": "x",
                             "verdict": "productive"}).status_code == 400
    assert client.post("/api/calibrate/answer",
                       json={"kind": "url", "pattern": "x",
                             "verdict": "maybe"}).status_code == 400
    # a title answer without an app would silently become an empty app rule
    assert client.post("/api/calibrate/answer",
                       json={"kind": "title", "pattern": "jira",
                             "verdict": "productive"}).status_code == 400


def test_skip_writes_nothing(conn, client):
    before = len(db.list_rules(conn))
    res = client.post("/api/calibrate/answer", json={
        "kind": "url", "pattern": "youtube.com", "verdict": "skip"})
    assert res.get_json()["skipped"] is True
    assert len(db.list_rules(conn)) == before


# --- regressions from running against a real database ----------------------
def test_legacy_database_is_migrated_on_connect(tmp_path):
    """A DB written before compound rules must self-heal on open.

    This was a real failure: only the daemon called init_db, so the dashboard
    opened an unmigrated file and every answer 500'd on the missing
    `rules.source` column — which looked like "the button does nothing".
    """
    import sqlite3

    path = tmp_path / "legacy.db"
    old = sqlite3.connect(str(path))
    old.executescript("""
        CREATE TABLE categories (id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE, is_work INTEGER NOT NULL DEFAULT 1,
            color TEXT NOT NULL DEFAULT '#888888');
        CREATE TABLE rules (id INTEGER PRIMARY KEY AUTOINCREMENT,
            priority INTEGER NOT NULL DEFAULT 100, match_type TEXT NOT NULL,
            pattern TEXT NOT NULL, category_id INTEGER NOT NULL);
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
    """)
    old.commit()
    old.close()

    conn = db.connect(str(path))                    # must migrate, not raise
    assert db._user_version(conn) == db.SCHEMA_VERSION

    cid = db.insert_category(conn, Category(name="Focus", is_work=True))
    rule_id = db.insert_rule(conn, Rule(
        match_type="url", pattern="x.com", category_id=cid, priority=5,
        source="calibration",
        conditions=[Condition(match_type="title", pattern="q")]))
    stored = next(r for r in db.list_rules(conn) if r.id == rule_id)
    assert stored.source == "calibration"
    assert len(stored.conditions) == 1


def test_ip_literals_produce_no_domain_candidate():
    """127.0.0.1 used to yield a nonsense "0.1" candidate."""
    assert calibrate._domain("127.0.0.1") is None
    assert calibrate._domain("http://192.168.1.24:8080/x") is None


def test_browsers_are_detected_from_data_not_a_hardcoded_list(conn):
    """Comet is a browser because it emits URLs, not because it's listed."""
    for i in range(10):
        _seg(conn, app="Comet", url="https://example.com", title=f"page {i}")
    for i in range(10):
        _seg(conn, app="SomeEditor", title=f"file {i}.py")

    browsers = calibrate.browser_apps(conn)
    assert "Comet" in browsers
    assert "SomeEditor" not in browsers


def test_app_window_chrome_is_not_offered_as_a_signal(conn):
    """Comet stamps "- Comet - General" on every title; those tokens described
    the app, not the activity, and dominated the queue on raw volume."""
    for i in range(20):
        _seg(conn, app="Comet", url=f"https://site{i}.example",
             title=f"Topic {i} thing - Comet - General", secs=1200)

    labels = {c.pattern for c in calibrate.mine_candidates(conn, now=NOW)
              if c.kind == "title"}
    assert "comet" not in labels
    assert "general" not in labels

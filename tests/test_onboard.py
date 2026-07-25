"""LLM onboarding: prompt generation, tolerant parsing, and applying a plan."""
from __future__ import annotations

import json

import pytest

from worktracker import db, onboard
from worktracker.categorize import defaults, productivity
from worktracker.models import Segment

NOW = 1_700_000_000.0
DAY = 86400.0


@pytest.fixture()
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    defaults.seed_defaults(c)
    productivity.seed(c)
    return c


def _seg(conn, *, app="Google Chrome", title=None, url=None, secs=1800.0,
         offset=DAY, idle=False):
    start = NOW - offset
    return db.insert_segment(conn, Segment(
        start_ts=start, end_ts=start + secs, app_name=app, window_title=title,
        url=url, is_idle=idle))


# --- prompt ----------------------------------------------------------------
def test_prompt_lists_the_users_apps_and_domains(conn):
    _seg(conn, app="Xcode", title="AppDelegate.swift", url=None, secs=7200)
    _seg(conn, url="https://dubious.example/x", title="something", secs=3600)

    text = onboard.build_prompt(conn, now=NOW)
    assert "Xcode" in text
    assert "dubious.example" in text
    assert "2h 00m" in text          # formatted durations, not raw seconds
    assert "```json" in text          # an explicit output contract
    for cat in onboard.ALLOWED_CATEGORIES:
        assert cat in text


def test_prompt_excludes_window_titles_by_default(conn):
    _seg(conn, url="https://example.com/x",
         title="Divorce settlement draft v3", secs=3600)

    assert "Divorce settlement" not in onboard.build_prompt(conn, now=NOW)
    assert "Divorce settlement" in onboard.build_prompt(
        conn, include_titles=True, now=NOW)


def test_prompt_skips_idle_and_trivial_time(conn):
    _seg(conn, url="https://idle.example", secs=9999, idle=True)
    _seg(conn, url="https://blip.example", secs=10)
    text = onboard.build_prompt(conn, now=NOW)
    assert "idle.example" not in text
    assert "blip.example" not in text


def test_inventory_folds_subdomains_together(conn):
    _seg(conn, url="https://mail.google.com/u/0", secs=1800)
    _seg(conn, url="https://drive.google.com/x", secs=1800)
    inv = onboard.inventory(conn, now=NOW)
    domains = dict(inv["domains"])
    assert domains.get("google.com") == pytest.approx(3600)


# --- parsing ---------------------------------------------------------------
_GOOD = '{"rules": [{"kind": "url", "pattern": "youtube.com", "category": "Distraction"}]}'


@pytest.mark.parametrize("text", [
    _GOOD,
    f"```json\n{_GOOD}\n```",
    f"```\n{_GOOD}\n```",
    f"Sure! Here you go:\n\n```json\n{_GOOD}\n```\n\nLet me know if you'd like changes.",
    f"Here is the classification:\n{_GOOD}",
])
def test_parses_every_shape_an_llm_actually_returns(text):
    plan = onboard.parse_response(text)
    assert plan == [{"kind": "url", "pattern": "youtube.com",
                     "category": "Distraction"}]


def test_parses_a_bare_list():
    plan = onboard.parse_response(
        '[{"kind": "app", "pattern": "Xcode", "category": "Coding"}]')
    assert plan[0]["pattern"] == "Xcode"


def test_tolerates_trailing_commas():
    plan = onboard.parse_response(
        '{"rules": [{"kind": "app", "pattern": "Xcode", "category": "Coding"},]}')
    assert len(plan) == 1


def test_normalizes_category_synonyms():
    plan = onboard.parse_response(json.dumps({"rules": [
        {"kind": "url", "pattern": "a.com", "category": "distracting"},
        {"kind": "url", "pattern": "b.com", "category": "Social Media"},
        {"kind": "url", "pattern": "c.com", "category": "productive"},
        {"kind": "app", "pattern": "Vim", "category": "development"},
    ]}))
    assert [p["category"] for p in plan] == [
        "Distraction", "Distraction", "Focus", "Coding"]


def test_accepts_type_as_an_alias_for_kind():
    plan = onboard.parse_response(
        '{"rules": [{"type": "app", "pattern": "Xcode", "category": "Coding"}]}')
    assert plan[0]["kind"] == "app"


def test_drops_bad_entries_but_keeps_the_good_ones():
    plan = onboard.parse_response(json.dumps({"rules": [
        {"kind": "url", "pattern": "good.com", "category": "Focus"},
        {"kind": "telepathy", "pattern": "x", "category": "Focus"},   # bad kind
        {"kind": "url", "pattern": "", "category": "Focus"},          # no pattern
        {"kind": "url", "pattern": "y.com", "category": "Vibes"},     # bad category
        "not even an object",
    ]}))
    assert [p["pattern"] for p in plan] == ["good.com"]


def test_deduplicates_repeated_patterns():
    plan = onboard.parse_response(json.dumps({"rules": [
        {"kind": "url", "pattern": "a.com", "category": "Focus"},
        {"kind": "url", "pattern": "A.com", "category": "Distraction"},
    ]}))
    assert len(plan) == 1


@pytest.mark.parametrize("text,message", [
    ("", "nothing pasted"),
    ("I'm sorry, I can't help with that.", "no JSON"),
    ('{"rules": [{"kind": "url"', "could not parse"),
    ('blah blah {"rules": [{"kind": "url"', "incomplete"),
    ('{"rules": []}', "no usable rules"),
    ('{"nope": 1}', "rules"),
])
def test_useless_input_raises_a_readable_error(text, message):
    with pytest.raises(onboard.PlanError, match=message):
        onboard.parse_response(text)


# --- applying --------------------------------------------------------------
def test_applying_a_plan_writes_rules_and_recategorizes(conn):
    _seg(conn, url="https://dubious.example/x", secs=3600)
    plan = onboard.parse_response(json.dumps({"rules": [
        {"kind": "url", "pattern": "dubious.example", "category": "Distraction"},
    ]}))
    result = onboard.apply_plan(conn, plan, now=NOW)

    assert result["added"] == 1
    assert result["changed"] == 1
    distraction = db.get_category_by_name(conn, "Distraction")
    assert db.query_segments(conn, NOW - 2 * DAY, NOW)[0].category_id == distraction.id


def test_onboarding_beats_seeds_but_loses_to_user_corrections(conn):
    from worktracker.categorize import calibrate

    plan = [{"kind": "url", "pattern": "youtube.com", "category": "Focus"}]
    onboard.apply_plan(conn, plan, recategorize=False)
    rule = next(r for r in db.list_rules(conn) if r.source == "onboard")
    assert rule.priority < 10                       # beats the seeded lists
    assert rule.priority > calibrate.CALIBRATION_PRIORITY   # loses to the user


def test_reapplying_replaces_the_previous_import(conn):
    onboard.apply_plan(conn, [
        {"kind": "url", "pattern": "a.com", "category": "Focus"}],
        recategorize=False)
    result = onboard.apply_plan(conn, [
        {"kind": "url", "pattern": "b.com", "category": "Focus"}],
        recategorize=False)

    assert result["removed"] == 1
    patterns = {r.pattern for r in db.list_rules(conn) if r.source == "onboard"}
    assert patterns == {"b.com"}


def test_applying_never_deletes_seed_or_calibration_rules(conn):
    others = [r.id for r in db.list_rules(conn)]
    onboard.apply_plan(conn, [
        {"kind": "url", "pattern": "a.com", "category": "Focus"}],
        recategorize=False)
    onboard.apply_plan(conn, [
        {"kind": "url", "pattern": "b.com", "category": "Focus"}],
        recategorize=False)
    still_there = {r.id for r in db.list_rules(conn)}
    assert set(others) <= still_there


def test_a_new_category_gets_created_with_the_right_work_flag(conn):
    conn.execute("DELETE FROM categories WHERE name = 'Distraction'")
    conn.commit()
    onboard.apply_plan(conn, [
        {"kind": "url", "pattern": "a.com", "category": "Distraction"}],
        recategorize=False)
    assert db.get_category_by_name(conn, "Distraction").is_work is False


# --- round trip through the API -------------------------------------------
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


def test_full_round_trip_through_the_dashboard(conn, client):
    import time
    start = time.time() - 7200
    db.insert_segment(conn, Segment(start_ts=start, end_ts=start + 3600,
                                    app_name="Chrome", url="https://dubious.example"))

    prompt = client.get("/api/onboard/prompt").get_json()
    assert "dubious.example" in prompt["prompt"]
    assert prompt["domains"] >= 1

    reply = ("Here you go!\n\n```json\n" + json.dumps({"rules": [
        {"kind": "url", "pattern": "dubious.example", "category": "Distraction"}
    ]}) + "\n```")
    res = client.post("/api/onboard/apply", json={"text": reply}).get_json()
    assert res["added"] == 1
    assert res["changed"] >= 1


def test_dry_run_changes_nothing(conn, client):
    before = len(db.list_rules(conn))
    res = client.post("/api/onboard/apply", json={
        "text": _GOOD, "dry_run": True}).get_json()
    assert res["count"] == 1
    assert len(db.list_rules(conn)) == before


def test_apply_endpoint_reports_unreadable_input(client):
    res = client.post("/api/onboard/apply", json={"text": "sorry, no."})
    assert res.status_code == 400
    assert "error" in res.get_json()

"""Tests for the rules CLI (worktracker/categorize/rules_cli.py).

Pure-logic: drives main(argv, conn=<in-memory conn>) for add/list/remove and
recategorize. The categorization engine is faked so the test runs whether or
not worktracker/categorize/engine.py exists yet (parallel build) — we install a
stub module under sys.modules so the CLI's lazy `from . import engine` resolves
to a controllable callable either way.
"""
from __future__ import annotations

import sys
import types

import pytest

from worktracker import db
from worktracker.categorize import rules_cli
from worktracker.models import Category, Segment


def _seed_categories(conn):
    coding = db.insert_category(
        conn, Category(name="Coding", is_work=True, color="#22aa55"))
    misc = db.insert_category(
        conn, Category(name="Miscellaneous", is_work=False, color="#888888"))
    return coding, misc


# --- add / list / remove ---------------------------------------------------
def test_add_resolves_category_and_inserts_rule(conn):
    coding, _ = _seed_categories(conn)
    rc = rules_cli.main(
        ["add", "--type", "app", "--pattern", "Code",
         "--category", "Coding", "--priority", "10"],
        conn=conn,
    )
    assert rc == 0
    rules = db.list_rules(conn)
    assert len(rules) == 1
    r = rules[0]
    assert r.match_type == "app"
    assert r.pattern == "Code"
    assert r.category_id == coding
    assert r.priority == 10


def test_add_unknown_category_is_error(conn):
    _seed_categories(conn)
    rc = rules_cli.main(
        ["add", "--type", "url", "--pattern", "x", "--category", "Nope"],
        conn=conn,
    )
    assert rc == 1
    assert db.list_rules(conn) == []  # nothing inserted


def test_add_default_priority(conn):
    _seed_categories(conn)
    rules_cli.main(
        ["add", "--type", "title", "--pattern", "Inbox", "--category", "Coding"],
        conn=conn,
    )
    assert db.list_rules(conn)[0].priority == 100


def test_list_outputs_rule(conn, capsys):
    coding, _ = _seed_categories(conn)
    rules_cli.main(
        ["add", "--type", "app", "--pattern", "Code", "--category", "Coding"],
        conn=conn,
    )
    capsys.readouterr()  # discard add output
    rc = rules_cli.main(["list"], conn=conn)
    out = capsys.readouterr().out
    assert rc == 0
    assert "Code" in out
    assert "Coding" in out  # category id rendered as name


def test_list_empty(conn, capsys):
    rc = rules_cli.main(["list"], conn=conn)
    assert rc == 0
    assert "no rules" in capsys.readouterr().out


def test_remove_deletes_rule(conn):
    coding, _ = _seed_categories(conn)
    rules_cli.main(
        ["add", "--type", "app", "--pattern", "Code", "--category", "Coding"],
        conn=conn,
    )
    rid = db.list_rules(conn)[0].id
    rc = rules_cli.main(["remove", "--id", str(rid)], conn=conn)
    assert rc == 0
    assert db.list_rules(conn) == []


# --- recategorize ----------------------------------------------------------
@pytest.fixture
def fake_engine(monkeypatch):
    """Install a stub worktracker.categorize.engine with a controllable
    `categorize`. Works whether or not the real engine module exists, because
    the CLI imports it lazily via `from . import engine`."""
    # Patch categorize on the REAL engine module (it exists post-integration).
    # The CLI's `from . import engine` resolves via the package attribute, so a
    # sys.modules swap is bypassed; setattr is auto-restored by monkeypatch.
    from worktracker.categorize import engine
    monkeypatch.setattr(engine, "categorize",
                        lambda seg, rules, categories: None, raising=False)
    return engine


def test_recategorize_updates_segment_categories(conn, capsys, fake_engine):
    coding, misc = _seed_categories(conn)
    # Two uncategorized segments: a "Code" one and a "Slack" one.
    s_code = db.insert_segment(conn, Segment(
        start_ts=100.0, end_ts=200.0, app_name="Code", app_bundle_id="x"))
    s_slack = db.insert_segment(conn, Segment(
        start_ts=300.0, end_ts=400.0, app_name="Slack", app_bundle_id="y"))

    # Engine: route the "Code" segment to Coding, everything else to Misc.
    def categorize(seg, rules, categories):
        if seg.app_name == "Code":
            return coding
        return misc

    fake_engine.categorize = categorize

    rc = rules_cli.main(["recategorize"], conn=conn)
    assert rc == 0

    by_id = {s.id: s for s in db.query_segments(conn, 0, 10_000)}
    assert by_id[s_code].category_id == coding
    assert by_id[s_slack].category_id == misc
    assert "2 segment" in capsys.readouterr().out


def test_recategorize_skips_unchanged(conn, capsys, fake_engine):
    coding, _ = _seed_categories(conn)
    # Already categorized as Coding; engine returns the same -> no update needed.
    sid = db.insert_segment(conn, Segment(
        start_ts=1.0, end_ts=2.0, app_name="Code", category_id=coding))
    fake_engine.categorize = lambda seg, rules, categories: coding

    rc = rules_cli.main(["recategorize"], conn=conn)
    assert rc == 0
    out = capsys.readouterr().out
    assert db.query_segments(conn, 0, 10)[0].category_id == coding
    assert "0 updated" in out


def test_recategorize_passes_rules_and_categories(conn, fake_engine):
    """Engine is handed the DB's rules and categories lists."""
    coding, misc = _seed_categories(conn)
    db.insert_segment(conn, Segment(start_ts=1.0, end_ts=9.0, app_name="Code"))
    seen = {}

    def categorize(seg, rules, categories):
        seen["rules"] = rules
        seen["categories"] = categories
        return None

    fake_engine.categorize = categorize
    rules_cli.main(["recategorize"], conn=conn)

    assert isinstance(seen["rules"], list)
    # Both seeded categories should be present in what the engine received.
    cat_names = {c.name for c in seen["categories"]}
    assert {"Coding", "Miscellaneous"} <= cat_names

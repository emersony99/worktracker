"""Tests for the default category/rule seeding (idempotent)."""
from worktracker import db
from worktracker.categorize.defaults import seed_defaults

_EXPECTED_CATEGORIES = {
    "Coding", "Comms", "Browsing", "Design", "Meetings", "Miscellaneous",
}


def test_seed_creates_categories_and_rules(conn):
    seed_defaults(conn)

    cats = db.list_categories(conn)
    names = {c.name for c in cats}
    assert _EXPECTED_CATEGORIES <= names

    # Browsing is non-work; the rest of the defaults count as work.
    by_name = {c.name: c for c in cats}
    assert by_name["Browsing"].is_work is False
    assert by_name["Coding"].is_work is True
    # Every default category got a real hex color.
    for name in _EXPECTED_CATEGORIES:
        assert by_name[name].color.startswith("#")

    rules = db.list_rules(conn)
    assert len(rules) > 0
    # Spot-check the documented starter rules resolve to the right categories.
    coding_id = by_name["Coding"].id
    comms_id = by_name["Comms"].id
    meetings_id = by_name["Meetings"].id
    design_id = by_name["Design"].id
    browsing_id = by_name["Browsing"].id

    rule_triples = {(r.match_type, r.pattern, r.category_id) for r in rules}
    assert ("app", "Code", coding_id) in rule_triples
    assert ("app", "Terminal", coding_id) in rule_triples
    assert ("app", "iTerm", coding_id) in rule_triples
    assert ("app", "Slack", comms_id) in rule_triples
    assert ("app", "Mail", comms_id) in rule_triples
    assert ("app", "Messages", comms_id) in rule_triples
    assert ("app", "zoom", meetings_id) in rule_triples
    assert ("app", "Meet", meetings_id) in rule_triples
    assert ("app", "Figma", design_id) in rule_triples
    assert ("app", "Sketch", design_id) in rule_triples
    assert ("url", "youtube", browsing_id) in rule_triples
    assert ("url", "reddit", browsing_id) in rule_triples


def test_seed_is_idempotent(conn):
    seed_defaults(conn)
    cats_after_first = db.list_categories(conn)
    rules_after_first = db.list_rules(conn)

    # A second call must not duplicate anything.
    seed_defaults(conn)
    cats_after_second = db.list_categories(conn)
    rules_after_second = db.list_rules(conn)

    assert len(cats_after_second) == len(cats_after_first)
    assert len(rules_after_second) == len(rules_after_first)

    # Names stay unique and unchanged.
    assert ({c.name for c in cats_after_second}
            == {c.name for c in cats_after_first})

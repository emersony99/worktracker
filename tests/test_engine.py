"""Tests for the pure rule-matching engine (worktracker/categorize/engine.py)."""
from worktracker.categorize.engine import categorize
from worktracker.models import Category, Rule, Segment


def _seg(app_name=None, url=None, window_title=None):
    return Segment(start_ts=0.0, end_ts=1.0, app_name=app_name, url=url,
                   window_title=window_title)


def test_priority_ordering_lowest_number_wins():
    seg = _seg(app_name="Visual Studio Code")
    # Both rules match the app name; the lower-priority-number rule must win,
    # regardless of the order they are passed in.
    low = Rule(match_type="app", pattern="code", category_id=11, priority=5)
    high = Rule(match_type="app", pattern="visual", category_id=22, priority=50)
    assert categorize(seg, [high, low], []) == 11
    assert categorize(seg, [low, high], []) == 11


def test_match_by_app_field():
    seg = _seg(app_name="Slack", url="github.com", window_title="general")
    rule = Rule(match_type="app", pattern="slack", category_id=7, priority=10)
    assert categorize(seg, [rule], []) == 7


def test_match_by_url_field():
    seg = _seg(app_name="Google Chrome", url="github.com", window_title="repo")
    rule = Rule(match_type="url", pattern="github", category_id=8, priority=10)
    assert categorize(seg, [rule], []) == 8


def test_match_by_title_field():
    seg = _seg(app_name="Preview", url=None, window_title="Quarterly Report.pdf")
    rule = Rule(match_type="title", pattern="report", category_id=9, priority=10)
    assert categorize(seg, [rule], []) == 9


def test_match_type_targets_only_its_field():
    # Pattern "github" appears in the url, but the rule tests the app field,
    # so it must NOT match.
    seg = _seg(app_name="Terminal", url="github.com", window_title="zsh")
    rule = Rule(match_type="app", pattern="github", category_id=99, priority=10)
    assert categorize(seg, [rule], []) is None


def test_case_insensitive_match():
    seg = _seg(app_name="VISUAL STUDIO CODE")
    rule = Rule(match_type="app", pattern="visual studio", category_id=42,
                priority=10)
    assert categorize(seg, [rule], []) == 42


def test_none_field_is_skipped():
    # The url field is None on the segment, so the url rule is skipped and the
    # next (title) rule wins.
    seg = _seg(app_name="Chrome", url=None, window_title="Inbox")
    url_rule = Rule(match_type="url", pattern="mail", category_id=1, priority=5)
    title_rule = Rule(match_type="title", pattern="inbox", category_id=2,
                      priority=10)
    assert categorize(seg, [url_rule, title_rule], []) == 2


def test_miscellaneous_fallback_when_no_rule_matches():
    seg = _seg(app_name="UnknownApp")
    rule = Rule(match_type="app", pattern="slack", category_id=7, priority=10)
    cats = [
        Category(name="Coding", is_work=True, id=1),
        Category(name="Miscellaneous", is_work=False, id=99),
    ]
    assert categorize(seg, [rule], cats) == 99


def test_returns_none_when_no_match_and_no_miscellaneous():
    seg = _seg(app_name="UnknownApp")
    rule = Rule(match_type="app", pattern="slack", category_id=7, priority=10)
    cats = [Category(name="Coding", is_work=True, id=1)]
    assert categorize(seg, [rule], cats) is None
    # Also with no rules and no categories at all.
    assert categorize(seg, [], []) is None

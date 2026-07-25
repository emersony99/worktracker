"""Rule-matching engine — pure logic, fully testable on any OS.

Given a Segment and the configured Rules/Categories, decide which category the
segment belongs to. Matching is a case-insensitive substring test of a rule's
``pattern`` against the segment field its ``match_type`` selects. Rules are
evaluated by ``priority`` ascending (lowest number wins); the first hit returns
its ``category_id``. With no hit, fall back to the "Miscellaneous" category if
one exists, otherwise ``None``.
"""
from __future__ import annotations

from typing import Optional

from ..models import Category, Rule, Segment

# Maps a rule's match_type to the Segment attribute it tests.
_FIELD_BY_MATCH_TYPE = {
    "app": "app_name",
    "url": "url",
    "title": "window_title",
}

_MISC_CATEGORY_NAME = "Miscellaneous"


def _test(seg: Segment, match_type: str, pattern: str) -> bool:
    """True if ``pattern`` occurs case-insensitively in the segment field that
    ``match_type`` selects. An unknown match_type or a None field is False."""
    field = _FIELD_BY_MATCH_TYPE.get(match_type)
    if field is None:
        return False
    value = getattr(seg, field, None)
    if value is None:
        return False
    return pattern.lower() in value.lower()


def categorize(seg: Segment, rules: list[Rule],
               categories: list[Category]) -> Optional[int]:
    """Return the category_id for ``seg`` per the rules, or the Miscellaneous
    fallback id, or None.

    Rules are evaluated in ascending ``priority`` order (lower number = higher
    priority). A rule matches when its ``pattern`` is found, case-insensitively,
    as a substring of the segment field selected by its ``match_type``
    (app→app_name, url→url, title→window_title). A rule whose target field is
    None — or whose match_type is unknown — is skipped.
    """
    for rule in sorted(rules, key=lambda r: r.priority):
        if not _test(seg, rule.match_type, rule.pattern):
            continue
        # Compound rules: every extra condition must hold too.
        if all(_test(seg, c.match_type, c.pattern) != c.negate
               for c in getattr(rule, "conditions", ())):
            return rule.category_id

    for cat in categories:
        if cat.name == _MISC_CATEGORY_NAME:
            return cat.id
    return None

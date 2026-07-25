"""Seed the default categories and starter rules.

`seed_defaults(conn)` is idempotent: it uses `db.get_category_by_name` to skip
categories that already exist, and skips rules whose (match_type, pattern,
category_id) triple is already present. Calling it twice is a no-op the second
time, so it is safe to run on every daemon start.

Pure stdlib — imports on any OS.
"""
from __future__ import annotations

import sqlite3

from .. import db
from ..models import Category, Rule

# (name, is_work, color). Browsing is treated as non-work; everything else
# counts toward worked time. Miscellaneous is the catch-all the engine falls
# back to for unmatched segments.
_DEFAULT_CATEGORIES: list[tuple[str, bool, str]] = [
    ("Coding", True, "#22aa55"),
    ("Comms", True, "#3b82f6"),
    ("Browsing", False, "#f59e0b"),
    ("Design", True, "#a855f7"),
    ("Meetings", True, "#ef4444"),
    ("Miscellaneous", True, "#9ca3af"),
]

# (category_name, match_type, pattern, priority). Patterns are matched
# case-insensitively as substrings by the engine; lower priority wins.
_DEFAULT_RULES: list[tuple[str, str, str, int]] = [
    ("Coding", "app", "Code", 10),
    ("Coding", "app", "Terminal", 10),
    ("Coding", "app", "iTerm", 10),
    ("Comms", "app", "Slack", 20),
    ("Comms", "app", "Mail", 20),
    ("Comms", "app", "Messages", 20),
    ("Meetings", "app", "zoom", 30),
    ("Meetings", "app", "Meet", 30),
    ("Design", "app", "Figma", 40),
    ("Design", "app", "Sketch", 40),
    ("Browsing", "url", "youtube", 50),
    ("Browsing", "url", "reddit", 50),
]


def seed_defaults(conn: sqlite3.Connection) -> None:
    """Create the default categories and starter rules if absent (idempotent)."""
    # Categories: name is UNIQUE, so get_category_by_name is the guard. Build a
    # name -> id map for the rules below as we go.
    cat_ids: dict[str, int] = {}
    for name, is_work, color in _DEFAULT_CATEGORIES:
        existing = db.get_category_by_name(conn, name)
        if existing is not None:
            cat_ids[name] = int(existing.id)
            continue
        cat_ids[name] = db.insert_category(
            conn, Category(name=name, is_work=is_work, color=color)
        )

    # Rules have no DB-level uniqueness constraint, so dedupe in Python against
    # what's already stored, keyed by (match_type, pattern, category_id).
    existing_rules = {
        (r.match_type, r.pattern, r.category_id) for r in db.list_rules(conn)
    }
    for cat_name, match_type, pattern, priority in _DEFAULT_RULES:
        category_id = cat_ids[cat_name]
        key = (match_type, pattern, category_id)
        if key in existing_rules:
            continue
        db.insert_rule(
            conn,
            Rule(
                match_type=match_type,
                pattern=pattern,
                category_id=category_id,
                priority=priority,
            ),
        )
        existing_rules.add(key)

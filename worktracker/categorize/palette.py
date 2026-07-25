"""Canonical category colours — one source of truth, used everywhere the
dashboard shows a category (donut + legend). Muted pastels for the dark UI.

The productivity pair is deliberate: Focus (productive) is a dark pastel purple,
Distraction a light pastel red. The rest are distinguishable, harmonious tones;
neutral browsing / misc stay grey.
"""
from __future__ import annotations

CATEGORY_COLORS = {
    "Focus": "#8B7EC8",          # dark pastel purple — productive
    "Distraction": "#EAA6A6",    # light pastel red
    "Coding": "#7FA8C9",         # soft blue
    "Comms": "#86C0B4",          # soft teal
    "Design": "#C79BC7",         # soft mauve
    "Meetings": "#D3B78C",       # soft amber
    "Browsing": "#8A8F9A",       # neutral grey
    "Miscellaneous": "#6C727C",  # dim grey
}
UNCATEGORIZED_COLOR = "#565C67"


def apply(conn) -> None:
    """Force every known category's stored colour to the canonical value."""
    from .. import db
    for c in db.list_categories(conn):
        want = CATEGORY_COLORS.get(c.name)
        if want and c.color != want:
            db.set_category_color(conn, c.id, want)

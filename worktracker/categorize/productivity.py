"""Website + app productivity classification, tuned to real usage.

Adds Focus (productive, counts as work) and Distraction (non-work) categories,
URL rules (domain -> category) and app rules (app -> category) that override the
generic "browser app -> Browsing" fallback, and sets Miscellaneous to non-work
so unknown time is not counted as productive. Idempotent.

Tune it: edit the maps and re-run `python -m worktracker.categorize.productivity`,
or use the CLI, e.g. `tracker rules add --type url --pattern figma.com --category Focus`.
"""
from __future__ import annotations

from .. import db
from ..models import Category, Rule

_URL_PRIORITY = 20   # beats the generic app->Browsing rule (priority 100)
_APP_PRIORITY = 15   # productive desktop apps

# domain substring -> category it counts as (productive browsing).
PRODUCTIVE = {
    "Coding": ["github.com", "gitlab.com", "stackoverflow.com", "stackexchange",
               "developer.mozilla", "readthedocs", "npmjs.com", "pypi.org",
               "colab.research.google", "kaggle.com", "docs.pytorch",
               "pytorch.org", "huggingface.co", "paperswithcode", "leetcode.com"],
    "Comms": ["mail.google", "gmail", "outlook.", "calendar.google", "slack.com"],
    "Meetings": ["zoom.us", "meet.google", "teams.microsoft", "whereby.com"],
    "Focus": ["docs.google", "drive.google", "sheets.google", "notion.so",
              "acorn.utoronto", "utoronto.ca", "quercus", "canvas", "coursera",
              "edx.org", "overleaf", "scholar.google", "arxiv.org",
              "wikipedia.org", "chatgpt.com", "claude.ai", "perplexity.ai",
              "platform.openai", "openai.com", "deepmind", "mlu-explain",
              "nousresearch", "distill.pub"],
}
# domain substring -> Distraction (non-work).
DISTRACTING = ["youtube.com", "reddit.com", "twitter.com", "x.com", "9gag",
               "instagram.com", "tiktok.com", "netflix.com", "twitch.tv",
               "facebook.com", "hulu.com", "disneyplus", "pinterest"]

# app-name substring -> category (non-browser desktop apps).
APP_RULES = {
    "Focus": ["Notion", "Claude", "Obsidian", "Zotero", "Preview", "Books", "Anki"],
    "Coding": ["Cursor", "Postman", "Docker", "Sublime Text"],
    "Design": ["Blender", "Affinity"],
    "Comms": ["Discord", "Outlook", "Spark", "Telegram", "WhatsApp"],
}


def _ensure_category(conn, name, is_work, color) -> int:
    existing = db.get_category_by_name(conn, name)
    if existing is not None:
        return existing.id
    return db.insert_category(conn, Category(name=name, is_work=is_work, color=color))


def _ensure_rule(conn, match_type, pattern, category_id, priority) -> None:
    for r in db.list_rules(conn):
        if (r.match_type == match_type and r.pattern == pattern
                and r.category_id == category_id):
            return
    db.insert_rule(conn, Rule(match_type=match_type, pattern=pattern,
                              category_id=category_id, priority=priority))


def seed(conn) -> None:
    """Create Focus + Distraction, add URL/app rules, make Misc non-work."""
    from . import palette

    focus = _ensure_category(conn, "Focus", True, palette.CATEGORY_COLORS["Focus"])
    distraction = _ensure_category(
        conn, "Distraction", False, palette.CATEGORY_COLORS["Distraction"])

    for cat_name, domains in PRODUCTIVE.items():
        cat = db.get_category_by_name(conn, cat_name)
        cid = cat.id if cat is not None else focus
        for d in domains:
            _ensure_rule(conn, "url", d, cid, _URL_PRIORITY)
    for d in DISTRACTING:
        _ensure_rule(conn, "url", d, distraction, _URL_PRIORITY)

    for cat_name, apps in APP_RULES.items():
        cat = db.get_category_by_name(conn, cat_name)
        cid = cat.id if cat is not None else focus
        for a in apps:
            _ensure_rule(conn, "app", a, cid, _APP_PRIORITY)

    # Unknown time should not count as "productive".
    misc = db.get_category_by_name(conn, "Miscellaneous")
    if misc is not None and misc.is_work:
        db.set_category_work(conn, misc.id, False)

    palette.apply(conn)


def main() -> int:
    conn = db.connect()
    db.init_db(conn)
    seed(conn)
    rules = db.list_rules(conn)
    print(f"tuned: {sum(r.match_type == 'url' for r in rules)} URL rules, "
          f"{sum(r.match_type == 'app' for r in rules)} app rules; Misc is non-work")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

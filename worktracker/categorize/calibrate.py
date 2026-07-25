"""Calibration: learn what *this* user finds productive, with no AI.

The shipped rules in `defaults.py` / `productivity.py` are a global guess. This
module replaces guessing with counting: it mines the user's own recent segments
for the signals that actually explain their unclassified time, ranks them by how
many minutes each one would resolve, and asks a short series of binary
questions. Every answer becomes an ordinary `rules` row, so the existing engine
does all the classifying — nothing here runs at categorize time.

Three candidate kinds are mined:

* ``url``   — a registrable-ish domain (``youtube.com``), the strongest signal.
* ``app``   — a non-browser app name (``Cursor``).
* ``title`` — a token from window titles, always scoped to the app it occurs in
  and emitted as a *compound* rule (app AND title contains token). This is what
  makes a browser splittable: "Chrome + Jira" can be productive while the rest
  of Chrome is not.

Ranking is by unresolved seconds, discounted by ambiguity: a title token spread
evenly over many domains explains little and is pushed down (`_distinctness`).
After each answer the caller re-mines, so answering ``youtube.com`` removes the
now-redundant ``- YouTube`` title token from the queue automatically.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from .. import db
from ..models import Category, Condition, Rule, Segment
from . import engine

# Beats every seeded rule (app=15, url=20, defaults=10..50, browser=100) so a
# calibration answer always wins. Dashboard one-off corrections use 1.
CALIBRATION_PRIORITY = 5
CORRECTION_PRIORITY = 1
CALIBRATION_SOURCE = "calibration"

# Categories that mean "we don't really know yet" — time in them is what
# calibration is trying to explain away.
UNRESOLVED_CATEGORIES = {"Miscellaneous", "Browsing"}

PRODUCTIVE_CATEGORY = "Focus"
DISTRACTING_CATEGORY = "Distraction"

# Fallback list only. The primary test is `browser_apps()` below, which infers
# browsers from the data — a hardcoded list silently mishandles whatever the
# user actually runs (this list originally lacked Comet, Dia and Chromium, so
# for those users no title tokens were mined at all).
_BROWSER_HINTS = ("chrome", "safari", "firefox", "arc", "edge", "brave",
                  "opera", "vivaldi", "orion", "zen", "comet", "dia",
                  "chromium", "duckduckgo", "tor browser")

# An app counts as a browser once this share of its segments carry a URL.
_BROWSER_URL_SHARE = 0.3

# A token appearing in more than this share of an app's *distinct* titles is
# that app's own chrome, not content — Comet stamps "- Comet - General" onto
# every title, so "comet" and "general" would otherwise top the queue on pure
# volume while telling us nothing. Learned per app rather than listed, so it
# works for any browser's title format.
#
# Document frequency, not time share: a user who leaves one page open all day
# would otherwise have its every word look like boilerplate. For the same
# reason the filter only applies once an app has enough distinct titles to
# make the ratio meaningful.
_MAX_TOKEN_DOC_SHARE = 0.55
_MIN_TITLES_FOR_CHROME_FILTER = 5

# Tokens that carry no signal: chrome-of-the-chrome, separators, boilerplate.
_STOPWORDS = {
    "the", "and", "for", "with", "you", "your", "new", "tab", "page", "home",
    "untitled", "document", "google", "search", "www", "com", "net", "org",
    "http", "https", "index", "default", "loading", "private", "window",
    "browsing", "inbox", "dashboard", "app", "apps", "web", "online", "free",
    "how", "what", "why", "from", "this", "that", "are", "was", "not", "all",
}

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.]{2,}")
_MIN_TOKEN_SECONDS = 300.0      # ignore tokens under 5 minutes of total time
_MIN_CANDIDATE_SECONDS = 120.0  # ignore any candidate under 2 minutes


@dataclass
class Candidate:
    """One thing to ask the user about."""
    kind: str                       # "url" | "app" | "title"
    pattern: str                    # the substring a rule would match on
    label: str                      # human-facing name
    seconds: float                  # unresolved time this would classify
    score: float                    # seconds after ambiguity discount
    app: Optional[str] = None       # for kind="title": the app it is scoped to
    examples: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        """Stable identity for the UI to echo back on answer."""
        return f"{self.kind}:{self.app or ''}:{self.pattern}"


# --- mining ----------------------------------------------------------------
def _domain(url: str) -> Optional[str]:
    """Registrable-ish domain from a URL or bare host.

    Strips scheme, path and a leading ``www.``, then keeps the last two labels
    so ``mail.google.com`` and ``drive.google.com`` both fold into
    ``google.com``. Deliberately naive — good enough for grouping, and it never
    touches the network.
    """
    host = url.strip().lower()
    host = re.sub(r"^[a-z]+://", "", host)
    host = host.split("/", 1)[0].split("?", 1)[0].split(":", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in host.split(".") if p]
    if len(parts) < 2:
        return None
    # An IP literal has no registrable domain — taking its last two labels
    # produced nonsense candidates like "0.1" from 127.0.0.1.
    if all(p.isdigit() for p in parts):
        return None
    return ".".join(parts[-2:])


def browser_apps(conn) -> set:
    """App names that behave like browsers, inferred from the data.

    Any app for which a meaningful share of segments carries a URL is a
    browser, whatever it happens to be called. This is what makes title-token
    mining work for browsers nobody hardcoded.
    """
    rows = conn.execute(
        """SELECT app_name,
                  COUNT(*) AS n,
                  SUM(CASE WHEN url IS NOT NULL AND url != '' THEN 1 ELSE 0 END) AS with_url
           FROM segments
           WHERE app_name IS NOT NULL AND app_name != ''
           GROUP BY app_name""").fetchall()
    return {r["app_name"] for r in rows
            if r["n"] and (r["with_url"] or 0) / r["n"] >= _BROWSER_URL_SHARE}


def _is_browser(app_name: Optional[str], known: Optional[set] = None) -> bool:
    """True if this app is a browser — by observation if we have data for it,
    otherwise by name."""
    if not app_name:
        return False
    if known is not None and app_name in known:
        return True
    name = app_name.lower()
    return any(h in name for h in _BROWSER_HINTS)


def _tokens(title: str) -> set[str]:
    """Lowercased content tokens from a window title, stopwords removed.

    A set, not a list: a token repeated inside one title says nothing more than
    a token appearing once, and we score by *time*, not by frequency.
    """
    out = set()
    for m in _TOKEN_RE.finditer(title):
        tok = m.group(0).lower().strip(".")
        if len(tok) < 3 or tok in _STOPWORDS or tok.isdigit():
            continue
        out.add(tok)
    return out


def _distinctness(spread: dict[str, float]) -> float:
    """1.0 when a token's time sits in one context, →0 as it spreads evenly.

    ``spread`` maps context (domain or app) -> seconds. This is the normalized
    Herfindahl index: sum of squared shares. A token like "jira" living wholly
    on one domain scores ~1 and is a great rule; a token like "notes" scattered
    across fifteen domains scores near 0 and would make a bad rule.
    """
    total = sum(spread.values())
    if total <= 0:
        return 0.0
    return sum((v / total) ** 2 for v in spread.values())


def _unresolved(seg: Segment, resolved_ids: set[int]) -> bool:
    """True if this segment's time is still unexplained.

    Idle time is never a question — the user was away, not distracted.
    """
    if seg.is_idle:
        return False
    return seg.category_id is None or seg.category_id not in resolved_ids


def mine_candidates(conn, *, days: int = 14, limit: int = 20,
                    now: Optional[float] = None) -> list[Candidate]:
    """Rank what to ask about, highest unresolved-time-explained first.

    Only segments whose category is currently unresolved (uncategorized,
    Miscellaneous, or Browsing) contribute, so already-classified time never
    generates a question and answered questions drop out on the next call.
    """
    end = datetime.now().timestamp() if now is None else now
    start = end - days * 86400

    cats = {c.id: c for c in db.list_categories(conn)}
    resolved_ids = {cid for cid, c in cats.items()
                    if c.name not in UNRESOLVED_CATEGORIES}

    url_secs: dict[str, float] = defaultdict(float)
    app_secs: dict[str, float] = defaultdict(float)
    url_examples: dict[str, set] = defaultdict(set)
    # token -> app -> seconds, and token -> domain -> seconds (for distinctness)
    tok_secs: dict[tuple[str, str], float] = defaultdict(float)
    tok_spread: dict[tuple[str, str], dict] = defaultdict(lambda: defaultdict(float))
    tok_examples: dict[tuple[str, str], set] = defaultdict(set)
    # For the window-chrome filter: distinct titles per app, and the distinct
    # titles each token appears in.
    app_titles: dict[str, set] = defaultdict(set)
    tok_titles: dict[tuple[str, str], set] = defaultdict(set)

    browsers = browser_apps(conn)
    for seg in db.query_segments(conn, start, end):
        if not _unresolved(seg, resolved_ids):
            continue
        secs = seg.duration
        if secs <= 0:
            continue

        dom = _domain(seg.url) if seg.url else None
        if dom:
            url_secs[dom] += secs
            if seg.window_title:
                url_examples[dom].add(seg.window_title[:80])
        elif seg.app_name and not _is_browser(seg.app_name, browsers):
            app_secs[seg.app_name] += secs

        # Title tokens, scoped to their app. Only for browsers and only when we
        # have a title — for a non-browser app the app rule is the better ask.
        if seg.window_title and seg.app_name and _is_browser(seg.app_name, browsers):
            app_titles[seg.app_name].add(seg.window_title)
            for tok in _tokens(seg.window_title):
                key = (seg.app_name, tok)
                tok_secs[key] += secs
                tok_spread[key][dom or "?"] += secs
                tok_examples[key].add(seg.window_title[:80])
                tok_titles[key].add(seg.window_title)

    out: list[Candidate] = []
    for dom, secs in url_secs.items():
        if secs < _MIN_CANDIDATE_SECONDS:
            continue
        out.append(Candidate(kind="url", pattern=dom, label=dom, seconds=secs,
                             score=secs,
                             examples=sorted(url_examples[dom])[:3]))
    for app, secs in app_secs.items():
        if secs < _MIN_CANDIDATE_SECONDS:
            continue
        out.append(Candidate(kind="app", pattern=app, label=app,
                             seconds=secs, score=secs))
    for (app, tok), secs in tok_secs.items():
        if secs < _MIN_TOKEN_SECONDS:
            continue
        # Drop the app's own window-title boilerplate: a token present in most
        # of that app's distinct titles describes the app, not the activity.
        n_titles = len(app_titles.get(app, ()))
        if n_titles >= _MIN_TITLES_FOR_CHROME_FILTER:
            if len(tok_titles[(app, tok)]) / n_titles > _MAX_TOKEN_DOC_SHARE:
                continue
        d = _distinctness(tok_spread[(app, tok)])
        # A token that merely re-states a domain we will also ask about is
        # redundant; the distinctness discount already demotes it, and the
        # domain question outranks it on raw seconds.
        out.append(Candidate(
            kind="title", pattern=tok, label=f'{app} — "{tok}"', seconds=secs,
            score=secs * d, app=app,
            examples=sorted(tok_examples[(app, tok)])[:3]))

    out.sort(key=lambda c: (-c.score, c.label))
    return out[:limit]


# --- applying answers ------------------------------------------------------
def _ensure_category(conn, name: str, is_work: bool) -> int:
    from . import palette

    existing = db.get_category_by_name(conn, name)
    if existing is not None:
        return int(existing.id)
    color = palette.CATEGORY_COLORS.get(name, "#888888")
    return db.insert_category(conn, Category(name=name, is_work=is_work,
                                             color=color))


def apply_answer(conn, candidate: Candidate, productive: bool, *,
                 source: str = CALIBRATION_SOURCE,
                 priority: int = CALIBRATION_PRIORITY) -> int:
    """Turn one binary answer into a rule and return the new rule id.

    A ``title`` candidate becomes a compound rule — match the app, AND require
    the token in the title — so the rest of that app is left alone.
    """
    category_id = _ensure_category(
        conn, PRODUCTIVE_CATEGORY if productive else DISTRACTING_CATEGORY,
        productive)

    if candidate.kind == "title":
        rule = Rule(match_type="app", pattern=candidate.app or "",
                    category_id=category_id, priority=priority, source=source,
                    conditions=[Condition(match_type="title",
                                          pattern=candidate.pattern)])
    else:
        rule = Rule(match_type=candidate.kind, pattern=candidate.pattern,
                    category_id=category_id, priority=priority, source=source)
    return db.insert_rule(conn, rule)


def recategorize(conn, *, days: int = 30, now: Optional[float] = None) -> int:
    """Re-run the engine over recent stored segments; return how many changed.

    Calibration only pays off if it applies retroactively — the user answers a
    question and immediately sees the minutes move. Idle segments are skipped.
    """
    end = datetime.now().timestamp() if now is None else now
    start = end - days * 86400

    rules = db.list_rules(conn)
    cats = db.list_categories(conn)
    changed = 0
    for seg in db.query_segments(conn, start, end):
        if seg.is_idle:
            continue
        new_id = engine.categorize(seg, rules, cats)
        if new_id != seg.category_id:
            db.update_segment_category(conn, seg.id, new_id)
            changed += 1

    _clear_rollups(conn, start, end)
    return changed


def _clear_rollups(conn, start: float, end: float) -> None:
    """Drop the daily_rollup cache for every day in [start, end].

    The rollup is derived from `segments`, so any bulk recategorization must
    invalidate it or the dashboard serves stale totals.
    """
    day = datetime.fromtimestamp(start).date()
    last = datetime.fromtimestamp(end).date()
    while day <= last:
        db.clear_rollup(conn, day.isoformat())
        day += timedelta(days=1)


def coverage(conn, *, days: int = 14, now: Optional[float] = None) -> dict:
    """How much recent active time is explained. Drives the progress readout."""
    end = datetime.now().timestamp() if now is None else now
    start = end - days * 86400

    cats = {c.id: c for c in db.list_categories(conn)}
    resolved_ids = {cid for cid, c in cats.items()
                    if c.name not in UNRESOLVED_CATEGORIES}

    total = resolved = 0.0
    for seg in db.query_segments(conn, start, end):
        if seg.is_idle:
            continue
        total += seg.duration
        if not _unresolved(seg, resolved_ids):
            resolved += seg.duration
    return {
        "total_seconds": int(total),
        "classified_seconds": int(resolved),
        "percent": round(100.0 * resolved / total, 1) if total > 0 else 0.0,
    }


def reset(conn) -> int:
    """Forget everything calibration learned. Returns rules removed."""
    return db.delete_rules_by_source(conn, CALIBRATION_SOURCE)

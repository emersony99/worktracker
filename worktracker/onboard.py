"""LLM-assisted onboarding: export an inventory, paste back a verdict.

Cold-start is the worst part of any time tracker — the shipped keyword lists
don't know the user's tools, so the first week of data is mostly
"Miscellaneous". Calibration fixes that by asking questions; this module fixes
it in one round trip instead.

The flow is deliberately manual, and that is a feature: worktracker never makes
a network call, so *the user* carries their data to whatever model they already
use and carries the answer back. Nothing is uploaded by the app, there is no
API key, and the exact text that would leave the machine is shown before it
leaves.

    build_prompt(conn)   -> text the user pastes into an LLM
    parse_response(text) -> the LLM's JSON, tolerantly extracted + validated
    apply_plan(conn, …)  -> rules written, history recategorized

Privacy: only *aggregates* go into the prompt — app names, registrable domains
and how much time each got. Window titles are excluded by default because they
are the most revealing thing the tracker stores (document names, subject lines,
message previews); ``include_titles=True`` opts in for people who want better
suggestions and accept the trade.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime
from typing import Optional

from . import db
from .categorize import calibrate
from .models import Category, Rule

# Sits below user corrections (1) and calibration answers (5) — an explicit
# in-app choice always beats a bulk import — but above every shipped seed rule
# (10+), so onboarding actually takes effect.
ONBOARD_PRIORITY = 8
ONBOARD_SOURCE = "onboard"

# Categories the model is allowed to choose from. Constrained on purpose: a
# free-form taxonomy would produce forty one-off categories and a useless
# dashboard.
ALLOWED_CATEGORIES = ("Coding", "Comms", "Design", "Meetings", "Focus",
                      "Browsing", "Distraction")

# Real LLM output drifts from any spec. Normalise the near-misses rather than
# rejecting a whole plan over one word.
_CATEGORY_ALIASES = {
    "distracting": "Distraction", "distractions": "Distraction",
    "entertainment": "Distraction", "social": "Distraction",
    "social media": "Distraction", "leisure": "Distraction",
    "personal": "Distraction", "news": "Distraction",
    "productive": "Focus", "work": "Focus", "deep work": "Focus",
    "study": "Focus", "learning": "Focus", "research": "Focus",
    "reading": "Focus", "writing": "Focus", "admin": "Focus",
    "code": "Coding", "development": "Coding", "dev": "Coding",
    "engineering": "Coding", "programming": "Coding",
    "communication": "Comms", "email": "Comms", "chat": "Comms",
    "messaging": "Comms", "slack": "Comms",
    "meeting": "Meetings", "calls": "Meetings", "video calls": "Meetings",
    "design": "Design", "creative": "Design",
    "browsing": "Browsing", "misc": "Browsing", "other": "Browsing",
    "neutral": "Browsing", "uncategorized": "Browsing",
}

_MIN_SECONDS = 120.0        # don't ask about trivia
_DEFAULT_DAYS = 30
_DEFAULT_LIMIT = 60         # keep the prompt inside any model's context


def _fmt_hm(seconds: float) -> str:
    m = int(seconds // 60)
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


# --- 1. build the prompt ---------------------------------------------------
def inventory(conn, *, days: int = _DEFAULT_DAYS, limit: int = _DEFAULT_LIMIT,
              include_titles: bool = False,
              now: Optional[float] = None) -> dict:
    """Aggregate recent activity into the facts the prompt is built from."""
    end = datetime.now().timestamp() if now is None else now
    start = end - days * 86400

    app_secs: dict[str, float] = defaultdict(float)
    dom_secs: dict[str, float] = defaultdict(float)
    dom_titles: dict[str, set] = defaultdict(set)
    browsers = calibrate.browser_apps(conn)
    total = 0.0

    for seg in db.query_segments(conn, start, end):
        if seg.is_idle or seg.duration <= 0:
            continue
        total += seg.duration
        dom = calibrate._domain(seg.url) if seg.url else None
        if dom:
            dom_secs[dom] += seg.duration
            if include_titles and seg.window_title:
                dom_titles[dom].add(seg.window_title[:70])
        elif seg.app_name and not calibrate._is_browser(seg.app_name, browsers):
            app_secs[seg.app_name] += seg.duration

    def top(d):
        return [(k, v) for k, v in
                sorted(d.items(), key=lambda kv: -kv[1])[:limit]
                if v >= _MIN_SECONDS]

    return {
        "days": days,
        "total_seconds": total,
        "apps": top(app_secs),
        "domains": top(dom_secs),
        "titles": {d: sorted(dom_titles[d])[:2] for d, _ in top(dom_secs)
                   if dom_titles.get(d)} if include_titles else {},
    }


def build_prompt(conn, *, days: int = _DEFAULT_DAYS, limit: int = _DEFAULT_LIMIT,
                 include_titles: bool = False,
                 now: Optional[float] = None) -> str:
    """The full text to paste into an LLM.

    Ends with a strict output contract. The parser is tolerant anyway, but
    asking for exactly one fenced JSON block makes a clean round trip the
    common case rather than the lucky one.
    """
    inv = inventory(conn, days=days, limit=limit, include_titles=include_titles,
                    now=now)

    lines: list[str] = []
    lines.append(
        "You are helping me configure a personal time tracker. Below is a "
        "summary of the applications and websites I used over the last "
        f"{inv['days']} days, with the time spent on each.")
    lines.append("")
    lines.append("Classify EVERY entry into exactly one of these categories:")
    lines.append("")
    lines.append("  Coding      - writing/reading code, terminals, dev tools, docs for developers")
    lines.append("  Comms       - email, chat, messaging")
    lines.append("  Meetings    - video calls")
    lines.append("  Design      - design and creative tools")
    lines.append("  Focus       - other genuinely productive work: writing, reading,")
    lines.append("                research, study, docs, spreadsheets, planning")
    lines.append("  Browsing    - neutral or ambiguous; could go either way")
    lines.append("  Distraction - entertainment, social media, endless scrolling,")
    lines.append("                anything I'd regret spending the afternoon on")
    lines.append("")
    lines.append("Use your judgement about what these tools are actually for. If an "
                 "entry is genuinely ambiguous, use Browsing rather than guessing.")
    lines.append("")

    if inv["apps"]:
        lines.append("## Applications")
        for name, secs in inv["apps"]:
            lines.append(f"- {name}  ({_fmt_hm(secs)})")
        lines.append("")

    if inv["domains"]:
        lines.append("## Websites")
        for name, secs in inv["domains"]:
            extra = ""
            if inv["titles"].get(name):
                examples = "; ".join(inv["titles"][name])
                extra = f"  e.g. {examples}"
            lines.append(f"- {name}  ({_fmt_hm(secs)}){extra}")
        lines.append("")

    lines.append("## Output format")
    lines.append("")
    lines.append("Reply with ONE json code block and nothing else. Use this exact shape:")
    lines.append("")
    lines.append("```json")
    lines.append('{"rules": [')
    lines.append('  {"kind": "app", "pattern": "Xcode", "category": "Coding"},')
    lines.append('  {"kind": "url", "pattern": "youtube.com", "category": "Distraction"}')
    lines.append(']}')
    lines.append("```")
    lines.append("")
    lines.append('- "kind" is "app" for applications, "url" for websites.')
    lines.append('- "pattern" must be copied EXACTLY as written above.')
    lines.append(f'- "category" must be one of: {", ".join(ALLOWED_CATEGORIES)}.')
    lines.append("- Include every entry listed above. Do not add entries that are not listed.")
    return "\n".join(lines)


# --- 2. parse the reply ----------------------------------------------------
class PlanError(ValueError):
    """The pasted text could not be read as a plan."""


def _extract_json(text: str) -> str:
    """Pull the JSON object out of whatever the user pasted.

    Handles a bare object, one wrapped in ``` fences (with or without a
    language tag), and an object surrounded by the model's commentary.
    """
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", stripped, re.DOTALL | re.IGNORECASE)
    if fence:
        stripped = fence.group(1).strip()

    if stripped.startswith("{") or stripped.startswith("["):
        return stripped

    # Fall back to the first balanced {...} span in the text.
    start = stripped.find("{")
    if start == -1:
        raise PlanError("no JSON found in the pasted text")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(stripped)):
        ch = stripped[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return stripped[start:i + 1]
    raise PlanError("the JSON in the pasted text is incomplete")


def _normalize_category(raw: str) -> Optional[str]:
    name = (raw or "").strip()
    for allowed in ALLOWED_CATEGORIES:
        if name.lower() == allowed.lower():
            return allowed
    return _CATEGORY_ALIASES.get(name.lower())


def parse_response(text: str) -> list[dict]:
    """Validated rule dicts from an LLM reply.

    Raises PlanError only when nothing usable is present; individual bad
    entries are dropped, because one malformed row should not cost the user
    the other fifty-nine.
    """
    if not (text or "").strip():
        raise PlanError("nothing pasted")

    blob = _extract_json(text)
    try:
        data = json.loads(blob)
    except ValueError:
        # Trailing commas are the single most common LLM JSON defect.
        try:
            data = json.loads(re.sub(r",\s*([}\]])", r"\1", blob))
        except ValueError as exc:
            raise PlanError(f"could not parse the JSON: {exc}") from exc

    raw_rules = data.get("rules") if isinstance(data, dict) else data
    if not isinstance(raw_rules, list):
        raise PlanError('expected a JSON object with a "rules" list')

    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_rules:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or item.get("type") or "").strip().lower()
        pattern = str(item.get("pattern") or item.get("name") or "").strip()
        category = _normalize_category(str(item.get("category") or ""))
        if kind not in ("app", "url") or not pattern or category is None:
            continue
        key = (kind, pattern.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": kind, "pattern": pattern, "category": category})

    if not out:
        raise PlanError("no usable rules found — check the format and try again")
    return out


# --- 3. apply --------------------------------------------------------------
def _is_work(category: str) -> bool:
    return category not in ("Distraction", "Browsing")


def apply_plan(conn, plan: list[dict], *, replace: bool = True,
               recategorize: bool = True, days: int = 365,
               now: Optional[float] = None) -> dict:
    """Write the plan as rules and recategorize history.

    ``replace`` clears any previous onboarding import first, so re-running with
    a better answer does not leave the old verdicts behind. Only rules this
    module wrote are touched.

    ``days`` defaults to a year rather than the usual month: onboarding is the
    moment the user's whole archive should stop saying "Miscellaneous", so it
    is worth the one-off pass over everything they have.
    """
    from .categorize import palette

    removed = db.delete_rules_by_source(conn, ONBOARD_SOURCE) if replace else 0

    cat_ids: dict[str, int] = {}
    for c in db.list_categories(conn):
        cat_ids[c.name] = int(c.id)

    added = 0
    for entry in plan:
        name = entry["category"]
        if name not in cat_ids:
            cat_ids[name] = db.insert_category(conn, Category(
                name=name, is_work=_is_work(name),
                color=palette.CATEGORY_COLORS.get(name, "#888888")))
        db.insert_rule(conn, Rule(
            match_type=entry["kind"], pattern=entry["pattern"],
            category_id=cat_ids[name], priority=ONBOARD_PRIORITY,
            source=ONBOARD_SOURCE))
        added += 1

    # Unknown time must not read as productive (mirrors productivity.seed).
    misc = db.get_category_by_name(conn, "Miscellaneous")
    if misc is not None and misc.is_work:
        db.set_category_work(conn, misc.id, False)
    palette.apply(conn)

    changed = (calibrate.recategorize(conn, days=days, now=now)
               if recategorize else 0)
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "coverage": calibrate.coverage(conn, now=now),
    }

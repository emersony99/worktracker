"""Command-line tool to manage categorization rules and re-run categorization.

Pure stdlib (argparse + sqlite3 via :mod:`worktracker.db`) so it imports on any
OS. Subcommands:

    add          add a rule (--type app|url|title --pattern P --category NAME
                 [--priority N])
    list         print all rules (priority ascending)
    remove       delete a rule by --id
    recategorize re-run the rule engine over every stored segment, writing the
                 resulting category back via db.update_segment_category

Category names are resolved to ids through :func:`worktracker.db.get_category_by_name`.

The categorization engine (:mod:`worktracker.categorize.engine`) is imported
*lazily inside* :func:`_cmd_recategorize` so this module stays importable even
while that sibling module is being built in parallel, and so importing the CLI
never drags in the engine (parallel-build / power safety).
"""
from __future__ import annotations

import argparse
from typing import Optional

from .. import db
from ..config import load_config
from ..models import Rule

# Span used to fetch *all* segments regardless of when they occurred. start_ts
# is REAL epoch-seconds; this lower/upper pair brackets any realistic timestamp.
_ALL_START = -1.0e18
_ALL_END = 1.0e18


def _resolve_category_id(conn, name: str) -> Optional[int]:
    """Return the id of the category named `name`, or None if it doesn't exist."""
    cat = db.get_category_by_name(conn, name)
    return None if cat is None else cat.id


def _cmd_add(args, conn) -> int:
    cid = _resolve_category_id(conn, args.category)
    if cid is None:
        print(f"error: no category named {args.category!r}")
        return 1
    rule = Rule(
        match_type=args.type,
        pattern=args.pattern,
        category_id=cid,
        priority=args.priority,
    )
    rule_id = db.insert_rule(conn, rule)
    print(f"added rule {rule_id}: [{args.type}] {args.pattern!r} -> "
          f"{args.category} (priority {args.priority})")
    return 0


def _cmd_list(args, conn) -> int:
    rules = db.list_rules(conn)
    if not rules:
        print("(no rules)")
        return 0
    # Map category ids to names for a friendlier listing.
    names = {c.id: c.name for c in db.list_categories(conn)}
    for r in rules:
        cat_name = names.get(r.category_id, str(r.category_id))
        print(f"{r.id}\tpriority={r.priority}\t[{r.match_type}]\t"
              f"{r.pattern!r} -> {cat_name}")
    return 0


def _cmd_remove(args, conn) -> int:
    db.delete_rule(conn, args.id)
    print(f"removed rule {args.id}")
    return 0


def _cmd_recategorize(args, conn) -> int:
    # Lazy import: keep the engine out of import time so the CLI loads even if
    # the engine module is still being built, and so parallel imports stay safe.
    from . import engine

    rules = db.list_rules(conn)
    categories = db.list_categories(conn)
    segments = db.query_segments(conn, _ALL_START, _ALL_END)

    changed = 0
    for seg in segments:
        new_cid = engine.categorize(seg, rules, categories)
        if new_cid != seg.category_id:
            db.update_segment_category(conn, seg.id, new_cid)
            changed += 1
    print(f"recategorized {len(segments)} segment(s); {changed} updated")
    return 0


_COMMANDS = {
    "add": _cmd_add,
    "list": _cmd_list,
    "remove": _cmd_remove,
    "recategorize": _cmd_recategorize,
}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="worktracker-rules",
        description="Manage categorization rules and re-run categorization.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add", help="add a categorization rule")
    p_add.add_argument("--type", required=True, choices=("app", "url", "title"),
                       help="which field the pattern matches")
    p_add.add_argument("--pattern", required=True,
                       help="case-insensitive substring to match")
    p_add.add_argument("--category", required=True,
                       help="name of the category this rule assigns")
    p_add.add_argument("--priority", type=int, default=100,
                       help="lower number = higher priority (default 100)")

    sub.add_parser("list", help="list all rules (priority ascending)")

    p_rm = sub.add_parser("remove", help="remove a rule by id")
    p_rm.add_argument("--id", type=int, required=True, help="rule id to delete")

    sub.add_parser(
        "recategorize",
        help="re-run the rule engine over every stored segment",
    )

    return parser


def main(argv: Optional[list[str]] = None, conn=None) -> int:
    """CLI entry point.

    `argv` is the argument list (defaults to ``sys.argv[1:]``). When `conn` is
    None a connection is opened from the configured ``db_path``; an
    externally-supplied connection (e.g. a test's in-memory DB) is used as-is
    and is left open for the caller to manage.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)

    owns_conn = conn is None
    if owns_conn:
        conn = db.connect(load_config().db_path)
    try:
        handler = _COMMANDS[args.command]
        return handler(args, conn)
    finally:
        if owns_conn:
            conn.close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

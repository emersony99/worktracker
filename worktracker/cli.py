"""`tracker` — the single command-line entry point.

Everything a user needs after installing: run the collector, open the
dashboard, do the LLM onboarding round trip, manage rules, and export or wipe
their data. Subcommands stay thin; the real work lives in the modules they
call, so this file is a router, not a place logic accumulates.
"""
from __future__ import annotations

import argparse
import sys
from typing import Optional

from . import config as _config
from . import db

__all__ = ["main"]


def _conn():
    return db.connect(_config.load_config().db_path)


def _seed(conn) -> None:
    from .categorize import defaults, productivity
    db.init_db(conn)
    defaults.seed_defaults(conn)
    productivity.seed(conn)


# --- commands --------------------------------------------------------------
def _cmd_init(args) -> int:
    conn = _conn()
    try:
        _seed(conn)
        print(f"database ready: {_config.load_config().db_path}")
    finally:
        conn.close()
    return 0


def _cmd_start(args) -> int:
    from .daemon import main as daemon_main
    return daemon_main()


def _cmd_dashboard(args) -> int:
    from .dashboard import server
    cfg = _config.load_config()
    port = args.port or cfg.dashboard_port
    conn = _conn()
    try:
        _seed(conn)
    finally:
        conn.close()
    print(f"dashboard: http://127.0.0.1:{port}  (ctrl-c to stop)")
    server.run(port=port)
    return 0


def _cmd_menubar(args) -> int:
    from . import menubar
    return menubar.main()


def _cmd_app(args) -> int:
    from . import appshell
    return appshell.main()


def _cmd_status(args) -> int:
    from . import aggregate
    from .classify import detector
    import datetime as _dt

    conn = _conn()
    try:
        today = _dt.date.today().isoformat()
        summary = aggregate.day_summary(conn, today)
        det = detector.stats(conn)
        n_rules = len(db.list_rules(conn))
        n_segs = conn.execute("SELECT COUNT(*) FROM segments").fetchone()[0]
    finally:
        conn.close()

    active = int(summary.get("active_sec", 0))
    print(f"today      {active // 3600}h {(active % 3600) // 60:02d}m active")
    print(f"segments   {n_segs}")
    print(f"rules      {n_rules}")
    print("detector   " + (
        f"trained on {det.get('examples')} examples"
        if det.get("trained") else "not trained yet"))
    return 0


def _cmd_onboard_prompt(args) -> int:
    from . import onboard

    conn = _conn()
    try:
        _seed(conn)
        text = onboard.build_prompt(conn, days=args.days,
                                    include_titles=args.include_titles)
    finally:
        conn.close()

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(text)

    if args.copy:
        _copy_to_clipboard(text)
        print("(copied to clipboard)", file=sys.stderr)
    return 0


def _cmd_onboard_apply(args) -> int:
    from . import onboard

    if args.file and args.file != "-":
        with open(args.file, encoding="utf-8") as fh:
            text = fh.read()
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        print("Paste the LLM's reply, then press Ctrl-D:\n", file=sys.stderr)
        text = sys.stdin.read()

    try:
        plan = onboard.parse_response(text)
    except onboard.PlanError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    conn = _conn()
    try:
        _seed(conn)
        if args.dry_run:
            for entry in plan:
                print(f"  {entry['kind']:4} {entry['pattern']:34} -> {entry['category']}")
            print(f"\n{len(plan)} rules (dry run — nothing written)")
            return 0
        result = onboard.apply_plan(conn, plan)
    finally:
        conn.close()

    print(f"applied {result['added']} rules "
          f"(replaced {result['removed']}), "
          f"{result['changed']} segments recategorized")
    print(f"{result['coverage']['percent']}% of your tracked time is now classified")
    return 0


def _cmd_train(args) -> int:
    from .classify import detector

    conn = _conn()
    try:
        stats = detector.train(conn)
        if stats.get("trained"):
            changed = detector.apply_to_history(conn)
            print(f"trained on {stats['examples']} examples "
                  f"({stats['classes']} categories, "
                  f"{int(stats['accuracy'] * 100)}% holdout accuracy)")
            print(f"{changed} segments relabelled")
        else:
            print("not enough labelled history yet — run "
                  "`tracker onboard` or use the dashboard's Calibrate button")
    finally:
        conn.close()
    return 0


def _cmd_bill(args) -> int:
    import datetime as _dt

    from . import billing

    end = args.end or _dt.date.today().isoformat()
    end_d = _dt.date.fromisoformat(end)
    start_d = end_d - _dt.timedelta(days=max(1, args.days) - 1)

    conn = _conn()
    try:
        if args.out:
            sheet = billing.export_timesheet_csv(
                conn, start_d.isoformat(), end_d.isoformat(), args.out,
                hourly_rate=args.rate, round_min=args.round)
            print(f"wrote {args.out}")
        else:
            sheet = billing.timesheet(
                conn, start_d.isoformat(), end_d.isoformat(),
                hourly_rate=args.rate, round_min=args.round)
    finally:
        conn.close()

    cur = sheet["currency"]
    has_rate = sheet["hourly_rate"] > 0
    print(f"\n  Billable hours — {sheet['start_date']} to {sheet['end_date']}")
    print(f"  {'Date':<12}{'Hours':>8}{'Sessions':>10}" +
          (f"{'Amount':>12}" if has_rate else ""))
    print("  " + "-" * (30 + (12 if has_rate else 0)))
    for r in sheet["days"]:
        line = f"  {r['date']:<12}{r['billable_hours']:>8.2f}{r['session_count']:>10}"
        if has_rate:
            line += f"{cur + ' ' + format(r['amount'], '.2f'):>12}"
        print(line)
    print("  " + "-" * (30 + (12 if has_rate else 0)))
    total = f"  {'TOTAL':<12}{sheet['total_hours']:>8.2f}{sheet['worked_days']:>9}d"
    if has_rate:
        total += f"{cur + ' ' + format(sheet['total_amount'], '.2f'):>12}"
    print(total)
    if not has_rate:
        print("\n  (set an hourly rate with --rate N, or in the dashboard, "
              "to see amounts)")
    return 0


def _cmd_export(args) -> int:
    from . import privacy

    conn = _conn()
    try:
        if args.format == "csv":
            privacy.export_csv(conn, args.out)
        else:
            privacy.export_json(conn, args.out)
    finally:
        conn.close()
    print(f"wrote {args.out}")
    return 0


def _cmd_wipe(args) -> int:
    from . import privacy

    if not args.yes:
        reply = input("Delete all recorded activity? Rules and categories are "
                      "kept. [y/N] ")
        if reply.strip().lower() not in ("y", "yes"):
            print("cancelled")
            return 1
    conn = _conn()
    try:
        privacy.wipe(conn)
    finally:
        conn.close()
    print("all recorded activity deleted")
    return 0


def _cmd_rules(args) -> int:
    from .categorize import rules_cli
    return rules_cli.main(args.rest)


def _copy_to_clipboard(text: str) -> bool:
    """Best-effort clipboard copy (pbcopy on macOS). Never fatal."""
    import subprocess
    for cmd in (["pbcopy"], ["xclip", "-selection", "clipboard"], ["wl-copy"]):
        try:
            subprocess.run(cmd, input=text.encode("utf-8"), check=True)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


# --- parser ----------------------------------------------------------------
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tracker",
        description="worktracker — a private, local-only work tracker.")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create and seed the database")
    sub.add_parser("start", help="run the collector in the foreground")
    sub.add_parser("app", help="open the dashboard in a native macOS window")
    sub.add_parser("menubar", help="run the menu-bar app (macOS)")
    sub.add_parser("status", help="show today's totals and setup state")
    sub.add_parser("train", help="retrain the on-device classifier now")

    d = sub.add_parser("dashboard", help="serve the local dashboard")
    d.add_argument("--port", type=int, default=None)

    ob = sub.add_parser(
        "onboard",
        help="set up categories in one round trip with an LLM you already use")
    obs = ob.add_subparsers(dest="onboard_command", required=True)

    obp = obs.add_parser("prompt", help="print the prompt to paste into an LLM")
    obp.add_argument("--days", type=int, default=30,
                     help="how much history to summarize (default 30)")
    obp.add_argument("--out", default=None, help="write to a file instead of stdout")
    obp.add_argument("--copy", action="store_true", help="also copy to the clipboard")
    obp.add_argument("--include-titles", action="store_true",
                     help="include example window titles (more revealing, "
                          "better suggestions)")

    oba = obs.add_parser("apply", help="apply the LLM's reply")
    oba.add_argument("file", nargs="?", default=None,
                     help="file containing the reply, or - for stdin")
    oba.add_argument("--dry-run", action="store_true",
                     help="show what would be applied and exit")

    b = sub.add_parser("bill", help="billable-hours timesheet for remote work")
    b.add_argument("--days", type=int, default=7,
                   help="how many days back to include (default 7)")
    b.add_argument("--end", default=None, help="last day, YYYY-MM-DD (default today)")
    b.add_argument("--rate", type=float, default=None,
                   help="hourly rate (defaults to your saved rate)")
    b.add_argument("--round", type=int, default=None, metavar="MIN",
                   help="round each day to N minutes (e.g. 15)")
    b.add_argument("--out", default=None, help="write an invoice CSV to this path")

    e = sub.add_parser("export", help="export all recorded segments")
    e.add_argument("out", help="output path")
    e.add_argument("--format", choices=("csv", "json"), default="csv")

    w = sub.add_parser("wipe", help="delete all recorded activity")
    w.add_argument("--yes", action="store_true", help="skip the confirmation")

    r = sub.add_parser("rules", help="manage categorization rules")
    r.add_argument("rest", nargs=argparse.REMAINDER)

    return p


_ONBOARD = {"prompt": _cmd_onboard_prompt, "apply": _cmd_onboard_apply}
_COMMANDS = {
    "init": _cmd_init, "start": _cmd_start, "app": _cmd_app,
    "dashboard": _cmd_dashboard,
    "menubar": _cmd_menubar, "status": _cmd_status, "train": _cmd_train,
    "bill": _cmd_bill,
    "export": _cmd_export, "wipe": _cmd_wipe, "rules": _cmd_rules,
}


def main(argv: Optional[list[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "onboard":
        return _ONBOARD[args.onboard_command](args)
    return _COMMANDS[args.command](args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

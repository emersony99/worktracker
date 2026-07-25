# Module Interfaces (contracts)

Every component codes against these signatures. They are fixed — if you believe
one needs to change, stop and flag it rather than diverging, because other
modules are being built in parallel against exactly these names and types.

Shared types live in `worktracker/models.py`: `AppInfo`, `Sample`, `Segment`,
`Category`, `Rule`, `CategoryTotal`, `AppTotal`.

Persistence lives in `worktracker/db.py` (already implemented). Key functions:
`connect(path) -> Connection`, `init_db(conn)`, `insert_segment(conn, seg) -> int`,
`query_segments(conn, start_ts, end_ts) -> list[Segment]`,
`update_segment_category(conn, segment_id, category_id)`,
`insert_category`, `list_categories`, `get_category_by_name`,
`insert_rule`, `list_rules(conn) -> list[Rule]` (priority asc), `delete_rule`,
`upsert_rollup(conn, date, category_id, app_name, work_seconds, idle_seconds)` (None category/app allowed),
`query_rollup(conn, date) -> list[dict]` (keys: date, category_id, app_name, work_seconds, idle_seconds; sentinels mapped back to None), `clear_rollup(conn, date)`,
`get_setting`, `set_setting`.

Config: `worktracker/config.py` → `Config` dataclass, `load_config()`, `save_config(cfg)`.
Logging: `worktracker/logging_setup.py` → `get_logger(name)`.

## macOS sensors (each importable on Linux; degrade to None/0.0 if framework absent)

| Module | Public API |
|---|---|
| `worktracker/mac/frontmost.py` | `get_frontmost_app() -> AppInfo` |
| `worktracker/mac/window_title.py` | `focused_window_title(pid: int) -> Optional[str]` |
| `worktracker/mac/browser_url.py` | `active_tab_url(bundle_id: str) -> Optional[str]` |
| `worktracker/mac/idle.py` | `idle_seconds() -> float`; `is_idle(threshold: float = 120.0) -> bool` |
| `worktracker/mac/app_switch.py` | `class AppSwitchListener(on_switch: Callable[[AppInfo], None])` with `.start()`, `.stop()` |

## Core logic (pure Python, fully testable on Linux)

| Module | Public API |
|---|---|
| `worktracker/segmenter.py` | `class Segmenter(min_seconds: float = 1.0)` with `feed(sample: Sample) -> Optional[Segment]` (returns a closed Segment when the key changes), `flush() -> Optional[Segment]`. A "key" = `(app_bundle_id, window_title, url, is_idle)`. |
| `worktracker/categorize/defaults.py` | `seed_defaults(conn) -> None` (idempotent; creates default Categories + Rules) |
| `worktracker/categorize/engine.py` | `categorize(seg: Segment, rules: list[Rule], categories: list[Category]) -> Optional[int]` (returns category_id; default-substring, case-insensitive, lowest-priority-number wins; unmatched → the "Miscellaneous" category id or None) |
| `worktracker/categorize/rules_cli.py` | `main(argv: list[str] | None = None) -> int` (subcommands: `add`, `list`, `remove`, `recategorize`) |
| `worktracker/aggregate.py` | `rollup_day(conn, date: str) -> list[CategoryTotal]`; `app_totals(conn, date: str) -> list[AppTotal]`; `rebuild_rollup(conn, date: str) -> None`; `work_seconds_for(conn, date: str) -> int`. `date` is local 'YYYY-MM-DD'. |
| `worktracker/stats.py` | `current_streak(conn, goal_hours: float) -> int`; `goal_progress(conn, date: str, goal_hours: float) -> float` (0..1+) |

## UI / reporting

| Module | Public API |
|---|---|
| `worktracker/dashboard/server.py` | `create_app(conn_factory) -> flask.Flask` with routes `/` (renders `dashboard.html`), `/api/today`, `/api/week`, `/api/apps?date=`, `/api/streak`. `run(port=None)` binds host `127.0.0.1`. |
| `worktracker/menubar.py` | `class TrackerApp(rumps.App)` showing today's worked time; menu: Open dashboard, Pause/Resume. `main()` entry. Importable on Linux (guard the rumps import). |
| `worktracker/report.py` | `daily_summary(conn, date: str) -> str` (plain-text/HTML summary); `notify(date)` best-effort macOS notification. |
| `worktracker/daemon.py` | `class Daemon(config: Config)` with `.run()`. Wires sensors → Segmenter → db. Event-driven via AppSwitchListener + backstop timer + idle suspension + batched writes. `main()` entry. |
| `worktracker/privacy.py` | `export_csv(conn, out_path)`, `export_json(conn, out_path)`, `wipe(conn)`, `domain_only(url) -> str`. |

## launchd packaging

`launchd/com.worktracker.agent.plist` (runs `python -m worktracker.daemon` at login,
background QoS) + `launchd/install.sh` / `uninstall.sh`.

## JSON shapes the dashboard front-end expects

- `/api/today` → `[{"category": str, "seconds": int, "is_work": bool, "color": str}]`
- `/api/apps`  → `[{"app": str, "seconds": int}]`
- `/api/week`  → `[{"date": "YYYY-MM-DD", "work_seconds": int}]`
- `/api/streak`→ `{"streak_days": int, "goal_hours": float, "today_progress": float}`

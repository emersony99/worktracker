#!/usr/bin/env python3
"""Launch the local dashboard at http://127.0.0.1:<dashboard_port>.

Run with the project's venv python:  .venv/bin/python3 run_dashboard.py
Binds to localhost only; Ctrl-C to stop.
"""
from worktracker import config, db
from worktracker.dashboard import server


def main() -> None:
    cfg = config.load_config()
    app = server.create_app(lambda: db.connect(cfg.db_path))
    print(f"worktracker dashboard → http://127.0.0.1:{cfg.dashboard_port}  (Ctrl-C to stop)")
    app.run(host="127.0.0.1", port=cfg.dashboard_port)


if __name__ == "__main__":
    main()

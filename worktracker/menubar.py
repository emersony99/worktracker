"""Menu-bar app (rumps). Shows today's worked time and offers Open dashboard +
a Pause/Resume toggle.

This module MUST import on Linux. `rumps` is mac-only, so we guard the import
and degrade to ``rumps = None``. The ``TrackerApp`` class is only *defined* when
rumps is present (it subclasses ``rumps.App``), and is only instantiated inside
``main()``. The pure helpers ``format_hms`` / ``build_title`` need no rumps and
are always available for testing on any OS.

See ../docs/doc.md §2.2 for the verified rumps Timer patterns.
"""
from __future__ import annotations

import webbrowser
from pathlib import Path
from typing import Optional

from . import config as config_mod
from .config import Config

try:  # rumps is macOS-only; keep this module importable on Linux.
    import rumps
except Exception:  # pragma: no cover - exercised on Linux where rumps is absent
    rumps = None


# Where the daemon looks to see whether tracking is paused. Touching this file
# pauses; removing it resumes. Lives next to the db/config under ~/.worktracker.
PAUSE_FLAG_PATH = "~/.worktracker/paused"


# --- pure helpers (no rumps needed; safe to import & test on any OS) --------
def format_hms(seconds: float) -> str:
    """Format a duration in seconds as ``'Xh Ym'`` (whole hours and minutes).

    Negative inputs are clamped to zero. Sub-minute remainders are dropped.
    """
    total = int(seconds)
    if total < 0:
        total = 0
    hours = total // 3600
    minutes = (total % 3600) // 60
    return f"{hours}h {minutes}m"


def build_title(seconds: float) -> str:
    """Build the menu-bar title string for a given worked-seconds count."""
    return f"⏳ {format_hms(seconds)}"  # ⏳ + "Xh Ym"


# --- pause flag helpers ------------------------------------------------------
def _pause_flag_file() -> Path:
    return Path(PAUSE_FLAG_PATH).expanduser()


def is_paused() -> bool:
    """True if the pause flag file currently exists."""
    return _pause_flag_file().exists()


def set_paused(paused: bool) -> None:
    """Create or remove the pause flag file the daemon reads."""
    p = _pause_flag_file()
    if paused:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch(exist_ok=True)
    else:
        try:
            p.unlink()
        except FileNotFoundError:
            pass


def _dashboard_url(cfg: Config) -> str:
    return f"http://127.0.0.1:{cfg.dashboard_port}/"


# --- rumps app (only defined when rumps is importable) ----------------------
if rumps is not None:  # pragma: no cover - requires macOS rumps to exercise

    class TrackerApp(rumps.App):
        """Menu-bar app: title shows today's worked time; menu offers
        'Open dashboard' and a 'Pause'/'Resume' toggle."""

        def __init__(self, cfg: Optional[Config] = None):
            self._cfg = cfg or config_mod.load_config()
            super().__init__(build_title(0), quit_button="Quit")
            self.menu = ["Open dashboard", "Pause"]
            # Reflect any pre-existing pause flag in the menu label.
            self._sync_pause_label()
            self.refresh(None)

        # --- menu actions ---------------------------------------------------
        @rumps.clicked("Open dashboard")
        def open_dashboard(self, _):
            webbrowser.open(_dashboard_url(self._cfg))

        @rumps.clicked("Pause")
        def toggle_pause(self, sender):
            # Flip the persisted flag, then mirror it onto the menu item label.
            set_paused(not is_paused())
            self._sync_pause_label()

        # --- helpers --------------------------------------------------------
        def _sync_pause_label(self) -> None:
            """Keep the toggle item's title in sync with the flag file."""
            item = self.menu.get("Pause") or self.menu.get("Resume")
            if item is not None:
                item.title = "Resume" if is_paused() else "Pause"

        @rumps.timer(config_mod.load_config().menubar_refresh_s)
        def refresh(self, _sender):
            """Periodically refresh the title with today's worked seconds.

            Lazy-imports the aggregator so this module stays importable even
            before aggregate.py exists / on platforms without its deps.
            """
            try:
                from . import aggregate
                from . import db
                from datetime import datetime

                conn = db.connect(self._cfg.db_path)
                try:
                    today = datetime.now().strftime("%Y-%m-%d")
                    worked = aggregate.work_seconds_for(conn, today)
                finally:
                    conn.close()
            except Exception:
                worked = 0
            self.title = build_title(worked)
            # Keep label correct even if the flag changed out from under us.
            self._sync_pause_label()


def main() -> None:
    """Entry point: build and run the menu-bar app. macOS-only at runtime."""
    if rumps is None:
        raise RuntimeError(
            "rumps is not available; the menu-bar app only runs on macOS."
        )
    TrackerApp().run()


if __name__ == "__main__":  # pragma: no cover
    main()

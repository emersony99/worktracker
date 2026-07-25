"""Configuration: dataclass with defaults + JSON load/save. Pure stdlib."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List

CONFIG_PATH = "~/.worktracker/config.json"


@dataclass
class Config:
    db_path: str = "~/.worktracker/worktracker.db"
    idle_threshold_s: int = 120          # away cutoff (Rize uses 120s)
    backstop_interval_s: int = 8         # slow sampler; event-driven is primary
    menubar_refresh_s: int = 60
    daily_goal_hours: float = 6.0
    dashboard_port: int = 5037           # bound to 127.0.0.1 only
    capture_url: str = "domain"          # "domain" | "full" | "off"
    excluded_bundles: List[str] = field(default_factory=list)

    # --- billing (remote workers invoicing by the hour) ------------------
    hourly_rate: float = 0.0             # 0 = unset; the dashboard prompts for it
    currency: str = "USD"                # ISO code; used only for display
    billing_round_min: int = 0           # round each day's billable time to this
                                         # many minutes (0/6/15 typical); 0 = off
    session_gap_min: int = 5             # gaps up to this long stay inside one
                                         # work session (coffee, quick idle)


def load_config(path: str = CONFIG_PATH) -> Config:
    p = Path(path).expanduser()
    if not p.exists():
        return Config()
    data = json.loads(p.read_text())
    base = asdict(Config())
    base.update({k: v for k, v in data.items() if k in base})
    return Config(**base)


def save_config(cfg: Config, path: str = CONFIG_PATH) -> None:
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(asdict(cfg), indent=2))

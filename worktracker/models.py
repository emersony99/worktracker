"""Shared data contracts. Every module imports these — do not change field
names or types without updating INTERFACES.md, since agents code against them.

Pure stdlib so this imports on any OS (no pyobjc here).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class AppInfo:
    """The foreground application at a moment in time."""
    bundle_id: Optional[str] = None
    name: Optional[str] = None
    pid: Optional[int] = None


@dataclass
class Sample:
    """A single observation of foreground state, produced by the daemon."""
    ts: float                      # epoch seconds
    app: AppInfo
    window_title: Optional[str] = None
    url: Optional[str] = None      # domain-only by default (see config.capture_url)
    is_idle: bool = False


@dataclass
class Segment:
    """A continuous run of identical (app, title, url, is_idle).

    This is the source-of-truth row written to the `segments` table.
    """
    start_ts: float
    end_ts: float
    app_bundle_id: Optional[str] = None
    app_name: Optional[str] = None
    window_title: Optional[str] = None
    url: Optional[str] = None
    is_idle: bool = False
    category_id: Optional[int] = None
    id: Optional[int] = None

    @property
    def duration(self) -> float:
        return max(0.0, self.end_ts - self.start_ts)


@dataclass
class Category:
    name: str
    is_work: bool = True
    color: str = "#888888"
    id: Optional[int] = None


@dataclass
class Condition:
    """An extra AND-ed test on a Rule. Same substring semantics as a Rule's own
    pattern; `negate` inverts it (field must NOT contain the pattern)."""
    match_type: str                # "app" | "url" | "title"
    pattern: str
    negate: bool = False
    rule_id: Optional[int] = None
    id: Optional[int] = None


@dataclass
class Rule:
    """A categorization rule. `pattern` is matched case-insensitively as a
    substring by the default engine; match_type selects the field to test.

    A rule fires only when its own pattern matches AND every Condition in
    `conditions` matches, so compound rules like "Chrome AND title contains
    Jira" are one rule. An empty `conditions` list is the classic behaviour.
    """
    match_type: str                # "app" | "url" | "title"
    pattern: str
    category_id: int
    priority: int = 100            # lower number = higher priority
    id: Optional[int] = None
    source: str = "manual"         # seed | calibration | correction | manual
    conditions: list["Condition"] = field(default_factory=list)


@dataclass
class CategoryTotal:
    category_id: Optional[int]
    category_name: str
    work_seconds: int = 0       # active time in this category IF it is a work category
    idle_seconds: int = 0
    active_seconds: int = 0     # active (non-idle) time in this category, work or not


@dataclass
class AppTotal:
    app_name: str
    seconds: int = 0


MATCH_TYPES = ("app", "url", "title")

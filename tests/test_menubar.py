"""Tests for worktracker.menubar pure helpers.

We only test the module-level pure helpers (`format_hms`, `build_title`). We do
NOT instantiate the rumps `TrackerApp` — rumps is macOS-only and absent on the
Linux CI box, and the task scopes this test to the pure logic.
"""
from __future__ import annotations

import pytest

from worktracker import menubar


def test_module_imports_without_rumps():
    """The module must import on Linux; rumps degrades to None there."""
    # If rumps is unavailable (Linux), the guard sets it to None and the
    # TrackerApp class is simply not defined. Either way, import succeeded.
    assert hasattr(menubar, "format_hms")
    assert hasattr(menubar, "build_title")


# --- format_hms -------------------------------------------------------------
@pytest.mark.parametrize(
    "seconds,expected",
    [
        (0, "0h 0m"),
        (59, "0h 0m"),            # sub-minute remainder dropped
        (60, "0h 1m"),
        (61, "0h 1m"),
        (3599, "0h 59m"),
        (3600, "1h 0m"),
        (3660, "1h 1m"),
        (3 * 3600 + 25 * 60, "3h 25m"),
        (25 * 3600 + 30 * 60 + 45, "25h 30m"),  # hours can exceed 24
    ],
)
def test_format_hms(seconds, expected):
    assert menubar.format_hms(seconds) == expected


def test_format_hms_clamps_negative():
    assert menubar.format_hms(-100) == "0h 0m"


def test_format_hms_truncates_float():
    # 90.9s -> 1m 30.9s -> "0h 1m"
    assert menubar.format_hms(90.9) == "0h 1m"


# --- build_title ------------------------------------------------------------
def test_build_title_contains_formatted_time():
    title = menubar.build_title(3660)
    assert "1h 1m" in title


def test_build_title_zero():
    title = menubar.build_title(0)
    assert "0h 0m" in title
    assert isinstance(title, str)


def test_build_title_uses_format_hms():
    # build_title should be consistent with format_hms for the same input.
    for secs in (0, 60, 3600, 12345):
        assert menubar.format_hms(secs) in menubar.build_title(secs)

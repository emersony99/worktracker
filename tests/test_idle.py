"""Tests for worktracker/mac/idle.py.

The `fake_quartz` fixture (tests/conftest.py) installs a stand-in Quartz module
with a controllable `._idle` value, so the idle logic can be exercised on Linux.
"""
from __future__ import annotations

import sys

import pytest

from worktracker.mac import idle


def test_idle_seconds_reads_quartz(fake_quartz):
    fake_quartz._idle = 42.5
    assert idle.idle_seconds() == pytest.approx(42.5)


def test_idle_seconds_returns_float(fake_quartz):
    fake_quartz._idle = 7
    val = idle.idle_seconds()
    assert isinstance(val, float)
    assert val == pytest.approx(7.0)


def test_is_idle_below_threshold(fake_quartz):
    fake_quartz._idle = 30.0
    assert idle.is_idle(120.0) is False


def test_is_idle_at_threshold(fake_quartz):
    # At the threshold counts as idle (>=).
    fake_quartz._idle = 120.0
    assert idle.is_idle(120.0) is True


def test_is_idle_above_threshold(fake_quartz):
    fake_quartz._idle = 300.0
    assert idle.is_idle(120.0) is True


def test_is_idle_default_threshold(fake_quartz):
    fake_quartz._idle = 119.999
    assert idle.is_idle() is False
    fake_quartz._idle = 120.0
    assert idle.is_idle() is True


def test_idle_seconds_zero_when_quartz_absent(monkeypatch):
    """On Linux (no Quartz), idle_seconds degrades to 0.0 and is_idle is False."""
    monkeypatch.setitem(sys.modules, "Quartz", None)  # force ImportError on import
    assert idle.idle_seconds() == 0.0
    assert idle.is_idle(120.0) is False


def test_uses_literal_fallback_when_constants_unbound(fake_quartz):
    """If the named event-type/state constants are unbound, the literal
    0xFFFFFFFF / HID-state fallbacks are used and the call still succeeds."""
    del fake_quartz.kCGAnyInputEventType
    del fake_quartz.kCGEventSourceStateHIDSystemState
    captured = {}

    def _fake(state, event_type):
        captured["state"] = state
        captured["event_type"] = event_type
        return 5.0

    fake_quartz.CGEventSourceSecondsSinceLastEventType = _fake
    assert idle.idle_seconds() == pytest.approx(5.0)
    assert captured["event_type"] == 0xFFFFFFFF
    assert captured["state"] == 1

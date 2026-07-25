"""Shared test fixtures. APPEND new fixtures; do not rewrite existing ones
(parallel agents rely on these)."""
from __future__ import annotations

import sqlite3
import sys
import types

import pytest

from worktracker import db as dbmod


@pytest.fixture
def conn():
    """In-memory DB with the schema applied."""
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    dbmod.init_db(c)
    yield c
    c.close()


@pytest.fixture
def fake_quartz(monkeypatch):
    """Stand-in `Quartz` module so mac code imports and idle is controllable."""
    mod = types.ModuleType("Quartz")
    mod._idle = 0.0
    mod.kCGEventSourceStateHIDSystemState = 1
    mod.kCGAnyInputEventType = 0xFFFFFFFF
    mod.kCGWindowListOptionOnScreenOnly = 1
    mod.kCGNullWindowID = 0
    mod.CGEventSourceSecondsSinceLastEventType = lambda state, ev: mod._idle
    monkeypatch.setitem(sys.modules, "Quartz", mod)
    return mod


@pytest.fixture
def fake_cocoa(monkeypatch):
    """Stand-in `Cocoa`/AppKit pieces for frontmost-app tests."""
    mod = types.ModuleType("Cocoa")

    class _App:
        def __init__(self, bid, name, pid):
            self._b, self._n, self._p = bid, name, pid
        def bundleIdentifier(self):
            return self._b
        def localizedName(self):
            return self._n
        def processIdentifier(self):
            return self._p

    class _WS:
        _front = _App("com.apple.Safari", "Safari", 321)
        def frontmostApplication(self):
            return self._front

    mod.NSWorkspace = types.SimpleNamespace(sharedWorkspace=lambda: _WS())
    mod._App = _App
    monkeypatch.setitem(sys.modules, "Cocoa", mod)
    return mod

"""Tests for worktracker.mac.frontmost.

The framework is faked via the shared `fake_cocoa` fixture (tests/conftest.py).
Extra fakes needed only here are defined locally so conftest stays untouched.
"""
from __future__ import annotations

import sys
import types

from worktracker.mac import frontmost
from worktracker.models import AppInfo


def test_maps_bundle_name_pid(fake_cocoa):
    """bundleIdentifier/localizedName/processIdentifier -> bundle_id/name/pid."""
    info = frontmost.get_frontmost_app()

    assert isinstance(info, AppInfo)
    # Defaults baked into the fake_cocoa fixture's frontmost app.
    assert info.bundle_id == "com.apple.Safari"
    assert info.name == "Safari"
    assert info.pid == 321


def test_reflects_changed_frontmost_app(fake_cocoa):
    """Reading the workspace each call picks up whatever is frontmost now."""
    # The fixture builds a fresh _WS() per sharedWorkspace() call and stores the
    # front app as a class attribute, so set it on the class to make it stick.
    ws = fake_cocoa.NSWorkspace.sharedWorkspace()
    type(ws)._front = fake_cocoa._App("com.microsoft.VSCode", "Code", 999)

    info = frontmost.get_frontmost_app()

    assert info.bundle_id == "com.microsoft.VSCode"
    assert info.name == "Code"
    assert info.pid == 999


def test_returns_empty_appinfo_when_cocoa_missing(monkeypatch):
    """No Cocoa (e.g. on Linux) -> AppInfo() with all None, and no raise."""
    # None in sys.modules makes `from Cocoa import ...` raise ImportError,
    # exercising the guard exactly as an absent framework would.
    monkeypatch.setitem(sys.modules, "Cocoa", None)

    info = frontmost.get_frontmost_app()

    assert isinstance(info, AppInfo)
    assert info.bundle_id is None
    assert info.name is None
    assert info.pid is None


def test_returns_empty_appinfo_when_no_frontmost(monkeypatch):
    """frontmostApplication() == None (e.g. nothing focused) -> empty AppInfo."""
    mod = types.ModuleType("Cocoa")

    class _WS:
        def frontmostApplication(self):
            return None

    mod.NSWorkspace = types.SimpleNamespace(sharedWorkspace=lambda: _WS())
    monkeypatch.setitem(sys.modules, "Cocoa", mod)

    info = frontmost.get_frontmost_app()

    assert isinstance(info, AppInfo)
    assert info.bundle_id is None
    assert info.name is None
    assert info.pid is None

"""Tests for worktracker.mac.window_title.

The `ApplicationServices` framework only exists on macOS, so we inject a fake
module into `sys.modules` (monkeypatch defined here, NOT in conftest, per the
parallel-build rules). The fake mimics the PyObjC out-parameter binding where
`AXUIElementCopyAttributeValue(elem, attr, None)` returns a `(err, value)`
tuple.
"""
from __future__ import annotations

import sys
import types

import pytest

from worktracker.mac import window_title

# AX error codes mirroring ApplicationServices: 0 == kAXErrorSuccess.
_SUCCESS = 0
_ERR = -25204  # kAXErrorCannotComplete (any nonzero works)

# Sentinel attribute-name constants used to drive the fake's behaviour.
_FOCUSED_WINDOW = "AXFocusedWindow"
_TITLE = "AXTitle"


class _FakeWindow:
    """An AX element standing in for a window, with a title attribute."""

    def __init__(self, title):
        self._title = title


class _FakeApp:
    """An AX element standing in for an application, with a focused window."""

    def __init__(self, window):
        self._window = window


def _make_fake_module(*, app_window, focus_err=_SUCCESS, title_err=_SUCCESS):
    """Build a fake `ApplicationServices` module.

    `app_window` is the focused-window element returned for the app (may be
    None). `focus_err` / `title_err` let tests force AX errors.
    """
    mod = types.ModuleType("ApplicationServices")
    mod.kAXFocusedWindowAttribute = _FOCUSED_WINDOW
    mod.kAXTitleAttribute = _TITLE

    def _create_application(pid):
        return _FakeApp(app_window)

    def _copy_attribute_value(elem, attr, out):
        # out is the None out-parameter placeholder; return (err, value).
        if attr == _FOCUSED_WINDOW:
            assert isinstance(elem, _FakeApp)
            return (focus_err, elem._window)
        if attr == _TITLE:
            assert isinstance(elem, _FakeWindow)
            return (title_err, elem._title)
        return (_ERR, None)

    mod.AXUIElementCreateApplication = _create_application
    mod.AXUIElementCopyAttributeValue = _copy_attribute_value
    return mod


def _install(monkeypatch, mod):
    monkeypatch.setitem(sys.modules, "ApplicationServices", mod)


def test_returns_title_for_focused_window(monkeypatch):
    win = _FakeWindow("My Document — Editor")
    mod = _make_fake_module(app_window=win)
    _install(monkeypatch, mod)
    assert window_title.focused_window_title(1234) == "My Document — Editor"


def test_none_when_framework_absent(monkeypatch):
    """No ApplicationServices in sys.modules and it can't be imported -> None."""
    monkeypatch.setitem(sys.modules, "ApplicationServices", None)
    assert window_title.focused_window_title(1234) is None


def test_none_when_no_focused_window(monkeypatch):
    """App has no focused window (value is None) -> graceful None."""
    mod = _make_fake_module(app_window=None)
    _install(monkeypatch, mod)
    assert window_title.focused_window_title(1234) is None


def test_none_on_focused_window_error(monkeypatch):
    """AX returns an error fetching the focused window -> None."""
    win = _FakeWindow("ignored")
    mod = _make_fake_module(app_window=win, focus_err=_ERR)
    _install(monkeypatch, mod)
    assert window_title.focused_window_title(1234) is None


def test_none_on_title_error(monkeypatch):
    """AX returns an error fetching the title -> None."""
    win = _FakeWindow("ignored")
    mod = _make_fake_module(app_window=win, title_err=_ERR)
    _install(monkeypatch, mod)
    assert window_title.focused_window_title(1234) is None


def test_none_when_title_missing(monkeypatch):
    """Focused window exists but its title is None -> None."""
    win = _FakeWindow(None)
    mod = _make_fake_module(app_window=win)
    _install(monkeypatch, mod)
    assert window_title.focused_window_title(1234) is None


def test_none_on_unexpected_exception(monkeypatch):
    """Any framework exception is swallowed and degrades to None."""
    mod = types.ModuleType("ApplicationServices")
    mod.kAXFocusedWindowAttribute = _FOCUSED_WINDOW
    mod.kAXTitleAttribute = _TITLE

    def _boom(pid):
        raise RuntimeError("AX exploded")

    mod.AXUIElementCreateApplication = _boom
    mod.AXUIElementCopyAttributeValue = lambda *a: (_ERR, None)
    _install(monkeypatch, mod)
    assert window_title.focused_window_title(1234) is None


def test_module_imports_without_framework():
    """Sanity: importing the module does not require ApplicationServices."""
    import importlib

    m = importlib.import_module("worktracker.mac.window_title")
    assert hasattr(m, "focused_window_title")

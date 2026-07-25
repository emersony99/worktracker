"""Tests for the app-switch listener.

The framework-free core (``handle_activation``) is driven with a fake
notification object exposing ``userInfo()``; we assert it produces the right
``AppInfo`` and calls ``on_switch``. The listener's start/stop wiring is then
exercised with Cocoa faked (so the NSObject subclass exists and a fake
notification center records the observer)."""
from __future__ import annotations

import sys
import types

import pytest

from worktracker import models
from worktracker.mac import app_switch


# --- local fakes (kept in this file; conftest is shared, leave it alone) -----
class _FakeRunningApp:
    """Mimics the bits of NSRunningApplication that we read."""

    def __init__(self, bundle_id, name, pid):
        self._b, self._n, self._p = bundle_id, name, pid

    def bundleIdentifier(self):  # noqa: N802 - Obj-C name
        return self._b

    def localizedName(self):  # noqa: N802 - Obj-C name
        return self._n

    def processIdentifier(self):  # noqa: N802 - Obj-C name
        return self._p


class _FakeNote:
    """Mimics an NSNotification: exposes userInfo()."""

    def __init__(self, user_info):
        self._user_info = user_info

    def userInfo(self):  # noqa: N802 - Obj-C name
        return self._user_info


def _note_for(app):
    return _FakeNote({app_switch.NSWorkspaceApplicationKey: app})


# --- core logic --------------------------------------------------------------
def test_handle_activation_calls_on_switch_with_appinfo():
    app = _FakeRunningApp("com.microsoft.VSCode", "Code", 4242)
    received = []
    out = app_switch.handle_activation(_note_for(app), received.append)

    assert isinstance(out, models.AppInfo)
    assert received == [out]
    assert out.bundle_id == "com.microsoft.VSCode"
    assert out.name == "Code"
    assert out.pid == 4242


def test_handle_activation_pid_coerced_to_int():
    app = _FakeRunningApp("com.apple.Safari", "Safari", "321")
    out = app_switch.handle_activation(_note_for(app), lambda _a: None)
    assert out.pid == 321 and isinstance(out.pid, int)


def test_handle_activation_no_app_in_userinfo_skips_callback():
    called = []
    out = app_switch.handle_activation(_FakeNote({}), called.append)
    assert out is None
    assert called == []


def test_handle_activation_dict_get_fallback():
    # userInfo that raises on __getitem__ but supports .get() still resolves.
    class _GetOnly:
        def __init__(self, d):
            self._d = d

        def __getitem__(self, k):
            raise TypeError("no subscripting")

        def get(self, k, default=None):
            return self._d.get(k, default)

    app = _FakeRunningApp("com.tinyspeck.slackmacgap", "Slack", 9)
    note = _FakeNote(_GetOnly({app_switch.NSWorkspaceApplicationKey: app}))
    out = app_switch.handle_activation(note, lambda _a: None)
    assert out is not None and out.name == "Slack"


def test_app_info_from_running_app_none():
    info = app_switch.app_info_from_running_app(None)
    assert info == models.AppInfo()


# --- listener wiring (Cocoa faked so the NSObject subclass exists) -----------
@pytest.fixture
def fake_cocoa_workspace(monkeypatch):
    """A Cocoa stand-in rich enough to define the observer + record wiring.

    Distinct from conftest's ``fake_cocoa`` (which lacks notificationCenter);
    defined locally per AGENTS.md (don't edit conftest)."""
    mod = types.ModuleType("Cocoa")

    class _NSObject:
        @classmethod
        def alloc(cls):
            return cls()

        def init(self):
            return self

    class _Center:
        def __init__(self):
            self.observers = []
            self.removed = []

        def addObserver_selector_name_object_(self, observer, sel, name, obj):
            self.observers.append((observer, sel, name, obj))

        def removeObserver_(self, observer):
            self.removed.append(observer)

    center = _Center()

    class _WS:
        def notificationCenter(self):
            return center

    mod.NSObject = _NSObject
    mod.NSWorkspace = types.SimpleNamespace(sharedWorkspace=lambda: _WS())
    mod.NSWorkspaceDidActivateApplicationNotification = "NSWorkspaceDidActivateApplicationNotification"
    monkeypatch.setitem(sys.modules, "Cocoa", mod)

    # app_switch also does `import objc` (for objc.super in initWithCallback_).
    # objc isn't installed on Linux/CI, so provide a stand-in whose super()
    # proxy delegates init() back to the instance (-> inherited _NSObject.init).
    fake_objc = types.ModuleType("objc")
    fake_objc.super = lambda cls, obj: obj
    monkeypatch.setitem(sys.modules, "objc", fake_objc)

    import importlib

    reloaded = importlib.reload(app_switch)
    monkeypatch.setattr(reloaded, "_center_for_test", center, raising=False)
    yield reloaded, center
    # restore the Linux-import version for other tests / modules
    monkeypatch.delitem(sys.modules, "Cocoa", raising=False)
    importlib.reload(app_switch)


def test_listener_start_registers_observer_and_dispatches(fake_cocoa_workspace):
    mod, center = fake_cocoa_workspace
    received = []
    listener = mod.AppSwitchListener(on_switch=received.append)
    listener.start()

    assert len(center.observers) == 1
    observer, sel, name, _obj = center.observers[0]
    assert sel == "handleActivate:"
    assert name == mod.NSWorkspaceDidActivateApplicationNotification

    # Simulate the run loop delivering a notification to the observer.
    app = _FakeRunningApp("com.apple.Terminal", "Terminal", 7)
    observer.handleActivate_(_note_for(app))
    assert received and received[0].name == "Terminal"

    listener.stop()
    assert center.removed == [observer]


def test_listener_start_is_noop_without_cocoa(monkeypatch):
    # With Cocoa absent (default Linux state), start()/stop() must not raise.
    monkeypatch.setattr(app_switch, "NSObject", None, raising=False)
    monkeypatch.setattr(app_switch, "NSWorkspace", None, raising=False)
    listener = app_switch.AppSwitchListener(on_switch=lambda _a: None)
    listener.start()
    listener.stop()  # no error == pass

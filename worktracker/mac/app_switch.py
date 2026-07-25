"""Event-driven app-switch listener (macOS, doc.md §1.3).

This is the power-efficient backbone of the daemon: work happens only when the
user switches apps, not on a poll. We observe
``NSWorkspaceDidActivateApplicationNotification`` on
``NSWorkspace.sharedWorkspace().notificationCenter()`` via a small ``NSObject``
subclass; each notification carries the freshly-activated
``NSRunningApplication`` under ``userInfo()['NSWorkspaceApplicationKey']``,
which we turn into an :class:`~worktracker.models.AppInfo` and hand to the
caller's ``on_switch`` callback.

A run loop MUST be pumping for these notifications to fire (doc.md §5): the
``NSWorkspace`` activation notification is only delivered while an active
``NSRunLoop`` is running. Host this listener inside the rumps app's run loop (or
a manually run ``NSRunLoop``); a stale/absent run loop is the classic
"app never shows up" bug.

Importable on Linux: the Cocoa import is guarded and the ``NSObject`` subclass
is only defined when Cocoa is present. With the framework absent, ``.start()``
is a graceful no-op so the daemon can run (degraded) on any OS.
"""
from __future__ import annotations

from typing import Callable, Optional

from ..models import AppInfo

# Guarded framework import — must not raise on Linux (AGENTS.md). When Cocoa is
# absent every symbol degrades to None and the NSObject subclass is skipped.
try:
    import objc  # type: ignore
    from Cocoa import (  # type: ignore
        NSObject,
        NSWorkspace,
        NSWorkspaceDidActivateApplicationNotification,
    )
except Exception:  # pragma: no cover - exercised only off-macOS
    objc = None  # type: ignore
    NSObject = None  # type: ignore
    NSWorkspace = None  # type: ignore
    NSWorkspaceDidActivateApplicationNotification = None  # type: ignore

# The userInfo key holding the activated NSRunningApplication (doc.md §1.3).
NSWorkspaceApplicationKey = "NSWorkspaceApplicationKey"


def app_info_from_running_app(app: object) -> AppInfo:
    """Build an :class:`AppInfo` from an ``NSRunningApplication``-like object.

    Reads ``bundleIdentifier()`` / ``localizedName()`` / ``processIdentifier()``
    (doc.md §1.2) defensively so a partial or odd object still yields a usable
    record rather than raising.
    """
    if app is None:
        return AppInfo()

    def _call(name: str):
        fn = getattr(app, name, None)
        if fn is None:
            return None
        try:
            return fn()
        except Exception:  # pragma: no cover - defensive
            return None

    bundle_id = _call("bundleIdentifier")
    name = _call("localizedName")
    pid = _call("processIdentifier")
    if pid is not None:
        try:
            pid = int(pid)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            pid = None
    return AppInfo(bundle_id=bundle_id, name=name, pid=pid)


def handle_activation(note: object, on_switch: Callable[[AppInfo], None]) -> Optional[AppInfo]:
    """Core, framework-free logic: notification -> AppInfo -> on_switch.

    Factored out of the NSObject handler so it is unit-testable on any OS with a
    fake notification object exposing ``userInfo()``. Reads
    ``note.userInfo()['NSWorkspaceApplicationKey']``, builds the
    :class:`AppInfo`, invokes ``on_switch`` with it, and returns it. If the
    notification carries no app, ``on_switch`` is not called and ``None`` is
    returned.
    """
    try:
        user_info = note.userInfo()
    except Exception:  # pragma: no cover - defensive
        return None
    if not user_info:
        return None

    app = None
    try:
        app = user_info[NSWorkspaceApplicationKey]
    except (KeyError, TypeError):
        get = getattr(user_info, "get", None)
        if get is not None:
            app = get(NSWorkspaceApplicationKey)
    if app is None:
        return None

    info = app_info_from_running_app(app)
    on_switch(info)
    return info


if NSObject is not None:  # only define the Obj-C subclass when Cocoa is present

    class _ActivationObserver(NSObject):
        """NSObject that receives the workspace activation notification.

        ``initWithCallback_`` follows PyObjC's designated-initializer pattern;
        the selector ``handleActivate:`` (registered below) maps to the Python
        method ``handleActivate_`` (doc.md §1.3).
        """

        def initWithCallback_(self, on_switch):  # noqa: N802 - Obj-C selector
            # Correct PyObjC super-init idiom. NSObject.init(self) raises
            # "Need 0 arguments, got 1" — init is bound via the Obj-C runtime.
            self = objc.super(_ActivationObserver, self).init()
            if self is None:  # pragma: no cover - defensive
                return None
            self._on_switch = on_switch
            return self

        def handleActivate_(self, note):  # noqa: N802 - Obj-C selector
            handle_activation(note, self._on_switch)

else:  # pragma: no cover - exercised only off-macOS
    _ActivationObserver = None  # type: ignore


class AppSwitchListener:
    """Observe app-activation notifications and call ``on_switch`` per switch.

    Usage::

        listener = AppSwitchListener(on_switch=lambda app: print(app))
        listener.start()   # registers the observer; needs a running run loop
        ...
        listener.stop()    # removes the observer

    A run loop must be pumping for ``on_switch`` to ever fire (see module
    docstring / doc.md §5). On a platform without Cocoa, ``start()`` is a no-op.
    """

    def __init__(self, on_switch: Callable[[AppInfo], None]) -> None:
        self.on_switch = on_switch
        self._observer = None
        self._center = None

    def start(self) -> None:
        """Register the activation observer on the workspace notification center.

        No-op (and safe to call) when Cocoa is unavailable or already started.
        """
        if NSObject is None or NSWorkspace is None:
            return
        if self._observer is not None:
            return
        self._observer = _ActivationObserver.alloc().initWithCallback_(self.on_switch)
        self._center = NSWorkspace.sharedWorkspace().notificationCenter()
        self._center.addObserver_selector_name_object_(
            self._observer,
            "handleActivate:",  # trailing colon required (doc.md §1.3)
            NSWorkspaceDidActivateApplicationNotification,
            None,
        )

    def stop(self) -> None:
        """Remove the observer. Safe to call when not started."""
        if self._observer is None:
            return
        if self._center is not None:
            try:
                self._center.removeObserver_(self._observer)
            except Exception:  # pragma: no cover - defensive
                pass
        self._observer = None
        self._center = None

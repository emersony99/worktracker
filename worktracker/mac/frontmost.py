"""Frontmost-application sensor (microtask 4).

Reads the foreground app via AppKit's ``NSWorkspace`` (doc.md §1.2). The Cocoa
import is guarded so this module imports on Linux; when the framework is absent
``get_frontmost_app`` degrades to an empty ``AppInfo`` (all ``None``) instead of
raising.
"""
from __future__ import annotations

from ..models import AppInfo


def get_frontmost_app() -> AppInfo:
    """Return the foreground application as an :class:`AppInfo`.

    Uses ``NSWorkspace.sharedWorkspace().frontmostApplication()`` and reads
    ``bundleIdentifier()`` / ``localizedName()`` / ``processIdentifier()``
    (doc.md §1.2). On non-macOS (or if Cocoa is otherwise unavailable, or if
    there is no frontmost app), returns ``AppInfo()`` with all fields ``None``.
    """
    # Import inside the function (not at module top level) so the module stays
    # importable on Linux and so test fakes injected into sys.modules are seen.
    try:
        from Cocoa import NSWorkspace
    except Exception:
        return AppInfo()

    try:
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return AppInfo()
        return AppInfo(
            bundle_id=app.bundleIdentifier(),
            name=app.localizedName(),
            pid=app.processIdentifier(),
        )
    except Exception:
        # Any unexpected framework error degrades to an empty AppInfo rather
        # than crashing the daemon's sampling loop.
        return AppInfo()

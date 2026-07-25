"""Focused-window title via the macOS Accessibility (AX) API.

Reads the title of the focused window of a given process using
`AXUIElementCreateApplication(pid)` → `kAXFocusedWindowAttribute` →
`kAXTitleAttribute` (doc.md §1.5 Option A).

**Permission required.** Reading window titles through the Accessibility API
requires the user to grant **Accessibility** permission to the host process in
System Settings → Privacy & Security → Accessibility. Without it the AX calls
return an error and this function degrades to ``None``.

Importable on non-macOS: the `ApplicationServices` framework is imported lazily
inside the function and guarded, so `import worktracker.mac.window_title` never
raises on Linux. When the framework is absent (or any AX call errors) the
function returns ``None``.
"""
from __future__ import annotations

from typing import Optional


def focused_window_title(pid: int) -> Optional[str]:
    """Return the title of the focused window of process ``pid``, or ``None``.

    Returns ``None`` when:
      * the `ApplicationServices` framework is unavailable (e.g. on Linux),
      * Accessibility permission has not been granted,
      * the process has no focused window, or
      * any Accessibility API call returns an error.

    Note: this requires **Accessibility** permission (System Settings →
    Privacy & Security → Accessibility) for the calling process.
    """
    try:
        from ApplicationServices import (  # type: ignore
            AXUIElementCreateApplication,
            AXUIElementCopyAttributeValue,
            kAXFocusedWindowAttribute,
            kAXTitleAttribute,
        )
    except ImportError:
        return None

    try:
        ax_app = AXUIElementCreateApplication(pid)
        if ax_app is None:
            return None
        # Argument 2 is an out-parameter; the PyObjC binding returns
        # (err, value). A non-zero err (or a None value) means failure.
        err, window = AXUIElementCopyAttributeValue(
            ax_app, kAXFocusedWindowAttribute, None
        )
        if err or window is None:
            return None
        err, title = AXUIElementCopyAttributeValue(
            window, kAXTitleAttribute, None
        )
        if err or title is None:
            return None
        return str(title)
    except Exception:
        # Any unexpected framework error degrades to None rather than crashing
        # the daemon.
        return None

"""Active browser tab URL via AppleScript (`osascript`).

Per docs/doc.md §1.6, the simplest reliable way to read the focused tab's URL is
an AppleScript run through `osascript` as a subprocess — no PyObjC binding
needed, so this module imports cleanly on any OS (it only uses stdlib
`subprocess`). The browser must be scriptable and the first call triggers an
Automation permission prompt on macOS; any failure (non-browser bundle id,
timeout, osascript error, missing binary) degrades to ``None``.

Prefer domain-only capture downstream for privacy/power (config.capture_url) —
this function returns whatever the browser reports; callers reduce it.
"""
from __future__ import annotations

import subprocess
from typing import Optional

# AppleScript to fetch the URL of the active tab / front document, keyed by the
# browser's bundle identifier. Chromium-family browsers (Chrome, Arc, Brave,
# Edge) share the "active tab of front window" grammar; Safari uses documents.
_CHROMIUM_SCRIPT = 'tell application "{app}" to get URL of active tab of front window'
_SAFARI_SCRIPT = 'tell application "Safari" to get URL of front document'

# bundle id -> AppleScript. Application names must match the on-disk app name
# AppleScript expects. Only known browsers are mapped; everything else is a
# non-browser and yields None.
_SCRIPTS: dict[str, str] = {
    "com.google.Chrome": _CHROMIUM_SCRIPT.format(app="Google Chrome"),
    "com.google.Chrome.canary": _CHROMIUM_SCRIPT.format(app="Google Chrome Canary"),
    "com.apple.Safari": _SAFARI_SCRIPT,
    "com.apple.SafariTechnologyPreview": (
        'tell application "Safari Technology Preview" to get URL of front document'
    ),
    "company.thebrowser.Browser": _CHROMIUM_SCRIPT.format(app="Arc"),  # Arc
    "com.brave.Browser": _CHROMIUM_SCRIPT.format(app="Brave Browser"),
    "com.microsoft.edgemac": _CHROMIUM_SCRIPT.format(app="Microsoft Edge"),
    "ai.perplexity.comet": _CHROMIUM_SCRIPT.format(app="Comet"),  # Perplexity Comet
    "com.vivaldi.Vivaldi": _CHROMIUM_SCRIPT.format(app="Vivaldi"),
    "com.operasoftware.Opera": _CHROMIUM_SCRIPT.format(app="Opera"),
    "org.chromium.Chromium": _CHROMIUM_SCRIPT.format(app="Chromium"),
}

_TIMEOUT_S = 2


def active_tab_url(bundle_id: str) -> Optional[str]:
    """Return the active tab/front-document URL for a known browser, else None.

    Returns ``None`` for any non-browser bundle id, on timeout (the script is
    given ``timeout=2``), on a nonzero osascript exit, when the browser reports
    no URL, or on any subprocess error (e.g. ``osascript`` not present off-Mac).
    """
    script = _SCRIPTS.get(bundle_id)
    if script is None:
        return None
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
        )
    except Exception:
        # subprocess.TimeoutExpired, FileNotFoundError (no osascript on Linux),
        # OSError, etc. — all degrade to None.
        return None
    if proc.returncode != 0:
        return None
    url = (proc.stdout or "").strip()
    return url or None

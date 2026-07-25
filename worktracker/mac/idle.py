"""System idle time via Quartz (doc.md §1.4).

`CGEventSourceSecondsSinceLastEventType(stateID, eventType)` returns the
seconds elapsed since the last HID input event (keyboard/mouse/tablet). The
value resets to ~0 on any activity, so read it on the slow backstop timer
rather than in a tight loop.

macOS-only, but importable on Linux: the `Quartz` import is guarded and the
functions degrade to ``0.0`` / never-idle when the framework is absent.
"""
from __future__ import annotations

# kCGAnyInputEventType — any keyboard/mouse/tablet input. Used as a fallback
# when the named constant is unbound in a given Quartz build (doc.md §1.4).
_ANY_INPUT_EVENT_TYPE = 0xFFFFFFFF
# kCGEventSourceStateHIDSystemState — hardware input source (value 1).
_HID_SYSTEM_STATE = 1


def idle_seconds() -> float:
    """Seconds since the last keyboard/mouse/tablet input event.

    Returns ``0.0`` when Quartz is unavailable (e.g. on Linux) so callers can
    treat "no signal" as "active".
    """
    try:
        import Quartz
    except ImportError:
        return 0.0

    func = getattr(Quartz, "CGEventSourceSecondsSinceLastEventType", None)
    if func is None:
        return 0.0

    state = getattr(Quartz, "kCGEventSourceStateHIDSystemState",
                    _HID_SYSTEM_STATE)
    event_type = getattr(Quartz, "kCGAnyInputEventType", _ANY_INPUT_EVENT_TYPE)
    try:
        return float(func(state, event_type))
    except Exception:
        return 0.0


def is_idle(threshold: float = 120.0) -> bool:
    """True when the user has been idle at or beyond ``threshold`` seconds.

    Default 120s matches the away cutoff used elsewhere (config.idle_threshold_s).
    """
    return idle_seconds() >= threshold

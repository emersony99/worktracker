"""Tracking daemon: wires the macOS sensors into the Segmenter and the DB.

Per docs/doc.md §1.3 and §5 the daemon is **event-driven**: an
``AppSwitchListener`` (NSWorkspace activation notifications) fires a sample on
every app switch — the power-efficient backbone. A slow **backstop timer**
(``config.backstop_interval_s``) also samples periodically so within-app context
changes (a new browser tab, a new window title) and idle transitions are caught
between switches. While the user is idle (``idle_seconds >= idle_threshold_s``)
sampling is suspended so we don't record time at the keyboard the user wasn't at.

Samples flow through the :class:`~worktracker.segmenter.Segmenter`, which emits a
closed :class:`~worktracker.models.Segment` whenever the key
``(app_bundle_id, window_title, url, is_idle)`` changes. Closed segments are
buffered and **batch-written** via :func:`worktracker.db.insert_segment` rather
than one write per tick (AGENTS.md: no per-tick DB writes).

Sibling modules (``worktracker.mac.*`` and ``worktracker.segmenter``) are
imported **lazily inside methods**, never at module top level, so this module
imports even on Linux and even while those siblings are still being built in
parallel. The only hard dependencies at import time are stdlib plus the shared
``models``/``db``/``config``/``logging_setup`` modules, which already exist.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import urlparse

from . import db
from .config import Config, load_config
from .logging_setup import get_logger
from .models import AppInfo, Sample, Segment


def _hostname(url: Optional[str]) -> Optional[str]:
    """Reduce a URL to its bare hostname (domain-only), for privacy/power.

    ``"https://docs.python.org/3/library/urllib.html?x=1" -> "docs.python.org"``.
    A value that already looks like a bare host is returned unchanged. Returns
    ``None`` for ``None``/empty input or anything unparseable. Kept local on
    purpose (see task spec) so the daemon does not depend on the privacy module,
    which may not exist yet in a parallel build.
    """
    if not url:
        return None
    try:
        parsed = urlparse(url)
    except Exception:
        return None
    host = parsed.hostname
    if host:
        return host
    # No scheme (e.g. "example.com/path") -> urlparse puts it all in `path`.
    text = (parsed.path or url).strip()
    if not text:
        return None
    # Strip any leftover "//", path, query, and credentials/port.
    text = text.lstrip("/")
    host = text.split("/", 1)[0].split("?", 1)[0]
    if "@" in host:
        host = host.rsplit("@", 1)[1]
    host = host.split(":", 1)[0]
    return host or None


@dataclass
class Sensors:
    """Bundle of sensor callables the daemon reads each sample.

    Defaulting to ``None`` lets tests pass fakes for any subset; the daemon
    fills the real macOS implementations lazily in :meth:`Daemon._sensors`.

    * ``frontmost()``        -> :class:`AppInfo`        (foreground app)
    * ``window_title(pid)``  -> ``Optional[str]``       (focused window title)
    * ``browser_url(bid)``   -> ``Optional[str]``       (active tab URL)
    * ``idle_seconds()``     -> ``float``               (seconds since input)
    """
    frontmost: Callable[[], AppInfo]
    window_title: Callable[[Optional[int]], Optional[str]]
    browser_url: Callable[[Optional[str]], Optional[str]]
    idle_seconds: Callable[[], float]


def _build_sample(now: float, sensors: Sensors, *, capture_url: str = "domain",
                  idle_threshold_s: float = 120.0) -> Sample:
    """Pure helper: assemble a :class:`Sample` from the sensor callables.

    No I/O of its own beyond invoking ``sensors`` — every framework call is
    behind one of the supplied callables, so tests drive this with plain fakes.

    * Reads the frontmost app; an empty/None app degrades to ``AppInfo()``.
    * Reads the focused window title for that app's pid (best-effort).
    * Reads the active browser tab URL by bundle id, then reduces it per
      ``capture_url``: ``"domain"`` -> hostname only, ``"full"`` -> as-is,
      ``"off"`` -> dropped. Any sensor exception degrades that field, never
      raising.
    * Computes ``is_idle`` from ``idle_seconds() >= idle_threshold_s``.
    """
    app = _safe(sensors.frontmost, default=AppInfo())
    if app is None:
        app = AppInfo()

    title = _safe(lambda: sensors.window_title(app.pid), default=None)

    url: Optional[str] = None
    if capture_url != "off":
        raw = _safe(lambda: sensors.browser_url(app.bundle_id), default=None)
        url = _hostname(raw) if capture_url == "domain" else (raw or None)

    idle = _safe(sensors.idle_seconds, default=0.0) or 0.0
    is_idle = idle >= idle_threshold_s

    return Sample(ts=now, app=app, window_title=title, url=url, is_idle=is_idle)


def _safe(fn: Callable, *, default):
    """Call ``fn`` returning ``default`` on any exception (sensor robustness)."""
    try:
        return fn()
    except Exception:
        return default


class Daemon:
    """Event-driven tracking daemon (see module docstring).

    Construct with a :class:`~worktracker.config.Config`; call :meth:`run` to
    block on the macOS run loop. The sampling logic (:meth:`process_once`) and
    the batched writer (:meth:`flush`) are independently testable: feed a
    :class:`Sensors` of fakes and an in-memory connection, no run loop needed.
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self.log = get_logger("worktracker.daemon")
        self._conn = None                       # opened lazily in run()
        self._segmenter = None                  # built lazily (sibling import)
        self._sensors_obj: Optional[Sensors] = None
        self._listener = None                   # AppSwitchListener
        self._timer: Optional[threading.Timer] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()           # guards segmenter + buffer
        self._pending: list[Segment] = []       # closed segments awaiting write
        self._paused = False
        self._rules = []                         # cached at run() for categorization
        self._categories = []
        self._model = None                       # classifier, cached at run()

    # --- lazy wiring -------------------------------------------------------
    def _make_segmenter(self):
        """Lazily import + build the Segmenter (sibling may not exist at import)."""
        from .segmenter import Segmenter  # lazy: parallel-built sibling
        return Segmenter()

    def _sensors(self) -> Sensors:
        """Lazily bind the real macOS sensor callables.

        Imports of ``worktracker.mac.*`` happen here, inside the method, so the
        daemon module imports cleanly without the frameworks present. Each
        sensor module already degrades to ``None``/``0.0`` off-Mac.
        """
        from .mac.frontmost import get_frontmost_app
        from .mac.window_title import focused_window_title
        from .mac.browser_url import active_tab_url
        from .mac.idle import idle_seconds

        return Sensors(
            frontmost=get_frontmost_app,
            window_title=lambda pid: focused_window_title(pid) if pid else None,
            browser_url=lambda bid: active_tab_url(bid) if bid else None,
            idle_seconds=idle_seconds,
        )

    # --- sampling ----------------------------------------------------------
    def process_once(self, conn, segmenter, sensors: Sensors,
                     now: Optional[float] = None) -> Optional[Segment]:
        """Take one sample, feed the segmenter, buffer & write any closed segment.

        Returns the closed :class:`Segment` if the segmenter emitted one this
        iteration (also written to ``conn``), else ``None``. Idle samples are
        still fed to the segmenter so that an idle stretch closes the prior
        active segment and is itself recorded as an ``is_idle`` segment.
        """
        if now is None:
            now = _now()
        sample = _build_sample(
            now, sensors,
            capture_url=self.config.capture_url,
            idle_threshold_s=float(self.config.idle_threshold_s),
        )
        if self._excluded(sample.app):
            return None

        with self._lock:
            closed = segmenter.feed(sample)
            if closed is not None:
                closed.category_id = self._categorize(closed)
                self._pending.append(closed)
        if closed is not None:
            self._flush_locked_safe(conn)
        return closed

    def _categorize(self, seg: Segment) -> Optional[int]:
        """Assign a category id from the cached rules + classifier.

        Rules decide first; the classifier only fills in what they leave
        unexplained, and only above its confidence threshold. Both the rules
        and the model are cached in memory (loaded in run()), so this stays
        pure/in-memory and is safe to call from any thread.
        """
        try:
            from .classify.detector import classify_segment  # lazy sibling
            cid, _how = classify_segment(
                seg, self._rules or [], self._categories or [], self._model)
            return cid
        except Exception:  # pragma: no cover - defensive
            return None

    def _load_model(self):
        """Load the stored classifier, retraining it first if it is stale.

        Never fatal: an untrained, stale-but-unretrainable, or corrupt model
        just means rules-only categorization, which is the previous behaviour.
        """
        try:
            from .classify import detector
            stats = detector.maybe_train(self._conn)
            if stats is not None:
                self.log.info("classifier trained: %s", stats)
            model = detector.load(self._conn)
            if model is not None:
                self.log.info("classifier loaded (%d weights, %d classes)",
                              len(model), len(model.classes))
            return model
        except Exception:  # pragma: no cover - defensive
            self.log.warning("classifier unavailable; using rules only")
            return None

    def _excluded(self, app: AppInfo) -> bool:
        """True if this app's bundle id is in ``config.excluded_bundles``."""
        bid = app.bundle_id
        return bool(bid) and bid in (self.config.excluded_bundles or [])

    # --- batched writes ----------------------------------------------------
    def flush(self, conn) -> int:
        """Write all buffered closed segments to ``conn``. Returns count written."""
        with self._lock:
            return self._flush_locked(conn)

    def _flush_locked(self, conn) -> int:
        if not self._pending:
            return 0
        batch, self._pending = self._pending, []
        written = 0
        for seg in batch:
            try:
                db.insert_segment(conn, seg)
                written += 1
            except Exception:  # pragma: no cover - defensive
                self.log.exception("failed to write segment; dropping")
        return written

    def _flush_locked_safe(self, conn) -> int:
        """flush() acquiring the lock again is fine (RLock-free path): the
        caller already released, so re-acquire here."""
        with self._lock:
            return self._flush_locked(conn)

    # --- run loop ----------------------------------------------------------
    def _tick(self, conn, segmenter, sensors: Sensors) -> None:
        """Backstop timer body: sample once unless paused, then reschedule."""
        if not self._paused and not self._stop.is_set():
            try:
                self.process_once(conn, segmenter, sensors)
            except Exception:  # pragma: no cover - defensive
                self.log.exception("backstop tick failed")
        self._schedule_backstop(conn, segmenter, sensors)

    def _schedule_backstop(self, conn, segmenter, sensors: Sensors) -> None:
        if self._stop.is_set():
            return
        interval = max(1, int(self.config.backstop_interval_s))
        self._timer = threading.Timer(
            interval, self._tick, args=(conn, segmenter, sensors))
        self._timer.daemon = True
        self._timer.start()

    def _on_switch(self, app: AppInfo) -> None:
        """AppSwitchListener callback: sample immediately on every app switch."""
        if self._paused or self._stop.is_set():
            return
        try:
            self.process_once(self._conn, self._segmenter, self._sensors_obj)
        except Exception:  # pragma: no cover - defensive
            self.log.exception("app-switch sample failed")

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def stop(self) -> None:
        """Stop sampling: cancel timer/listener and flush remaining segments."""
        self._stop.set()
        if self._timer is not None:
            self._timer.cancel()
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:  # pragma: no cover - defensive
                pass
        if self._segmenter is not None and self._conn is not None:
            try:
                with self._lock:
                    tail = self._segmenter.flush()
                    if tail is not None:
                        self._pending.append(tail)
                self.flush(self._conn)
            except Exception:  # pragma: no cover - defensive
                self.log.exception("final flush failed")

    def run(self) -> None:  # pragma: no cover - requires macOS run loop
        """Wire sensors -> Segmenter -> db and block on the macOS run loop.

        Starts the event-driven ``AppSwitchListener`` plus the backstop timer,
        then pumps the Cocoa run loop (required for NSWorkspace notifications to
        fire, per doc.md §5). On Linux / when AppKit is unavailable it falls back
        to a plain timer loop driven by the stop event so the process still runs.
        """
        # check_same_thread=False: the run-loop thread and the backstop timer
        # thread both write; the daemon serializes those writes with self._lock.
        self._conn = db.connect(self.config.db_path, check_same_thread=False)
        db.init_db(self._conn)
        self._rules = db.list_rules(self._conn)          # cache for categorization
        self._categories = db.list_categories(self._conn)
        self._model = self._load_model()
        self._segmenter = self._make_segmenter()
        self._sensors_obj = self._sensors()
        self.log.info("daemon starting (backstop=%ss, idle=%ss)",
                      self.config.backstop_interval_s,
                      self.config.idle_threshold_s)

        # Event-driven core: fire a sample on every app activation.
        try:
            from .mac.app_switch import AppSwitchListener  # lazy sibling
            self._listener = AppSwitchListener(self._on_switch)
            self._listener.start()
        except Exception:
            self.log.warning("AppSwitchListener unavailable; backstop timer only")
            self._listener = None

        self._schedule_backstop(self._conn, self._segmenter, self._sensors_obj)

        try:
            self._run_loop()
        finally:
            self.stop()
            try:
                self._conn.close()
            except Exception:
                pass

    def _run_loop(self) -> None:  # pragma: no cover - environment dependent
        """Pump the Cocoa run loop if present, else block on the stop event."""
        try:
            from AppKit import NSRunLoop          # lazy; macOS only
            from Foundation import NSDate
        except Exception:
            # No AppKit (e.g. Linux): just keep the process alive; the daemon
            # timer thread does the sampling until stop() is called.
            while not self._stop.wait(timeout=1.0):
                pass
            return
        loop = NSRunLoop.currentRunLoop()
        while not self._stop.is_set():
            loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(1.0))


def _now() -> float:
    """Wall-clock epoch seconds (wrapped so tests can inject `now=`)."""
    import time
    return time.time()


def main() -> int:  # pragma: no cover - entry point
    """Entry point for ``python -m worktracker.daemon``."""
    cfg = load_config()
    daemon = Daemon(cfg)
    try:
        daemon.run()
    except KeyboardInterrupt:
        daemon.stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

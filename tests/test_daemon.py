"""Tests for the tracking daemon's pure sampling + batched-write logic.

The daemon imports its macOS sensor siblings lazily, so here we never import
``worktracker.mac.*`` — instead we drive ``_build_sample`` / ``process_once``
with plain fake callables and a fake Segmenter that mirrors the published
contract (emit a closed Segment when the key changes). Persistence uses a real
in-memory SQLite connection via ``db.connect(':memory:')`` + ``db.init_db``.
"""
from __future__ import annotations

from typing import Optional

from worktracker import db
from worktracker.daemon import Daemon, Sensors, _build_sample, _hostname
from worktracker.config import Config
from worktracker.models import AppInfo, Sample, Segment


# --- fakes -----------------------------------------------------------------
def make_sensors(*, app: AppInfo, title: Optional[str] = None,
                 url: Optional[str] = None, idle: float = 0.0) -> Sensors:
    """Build a Sensors of constant fakes (no real mac modules imported)."""
    return Sensors(
        frontmost=lambda: app,
        window_title=lambda pid: title,
        browser_url=lambda bid: url,
        idle_seconds=lambda: idle,
    )


class FakeSegmenter:
    """Minimal stand-in for worktracker.segmenter.Segmenter.

    Key = (app_bundle_id, window_title, url, is_idle). ``feed`` returns a closed
    Segment spanning the previous key's run when the key changes, else None;
    ``flush`` closes the final open run.
    """

    def __init__(self):
        self._open: Optional[Sample] = None
        self._start: float = 0.0

    @staticmethod
    def _key(s: Sample):
        return (s.app.bundle_id, s.window_title, s.url, s.is_idle)

    def feed(self, sample: Sample) -> Optional[Segment]:
        if self._open is None:
            self._open, self._start = sample, sample.ts
            return None
        if self._key(sample) == self._key(self._open):
            return None
        closed = self._close(self._open, self._start, sample.ts)
        self._open, self._start = sample, sample.ts
        return closed

    def flush(self) -> Optional[Segment]:
        if self._open is None:
            return None
        closed = self._close(self._open, self._start, self._open.ts)
        self._open = None
        return closed

    @staticmethod
    def _close(s: Sample, start: float, end: float) -> Segment:
        return Segment(
            start_ts=start, end_ts=end,
            app_bundle_id=s.app.bundle_id, app_name=s.app.name,
            window_title=s.window_title, url=s.url, is_idle=s.is_idle,
        )


def mem_conn():
    conn = db.connect(":memory:")
    db.init_db(conn)
    return conn


# --- _hostname -------------------------------------------------------------
def test_hostname_reduces_full_url():
    assert _hostname("https://docs.python.org/3/library/x.html?q=1") == "docs.python.org"


def test_hostname_bare_host_and_none():
    assert _hostname("example.com/path?a=b") == "example.com"
    assert _hostname("https://user:pw@host.example.com:8443/x") == "host.example.com"
    assert _hostname(None) is None
    assert _hostname("") is None


# --- _build_sample ---------------------------------------------------------
def test_build_sample_full():
    app = AppInfo(bundle_id="com.google.Chrome", name="Chrome", pid=42)
    sensors = make_sensors(app=app, title="Inbox",
                           url="https://mail.google.com/u/0/#inbox", idle=3.0)
    s = _build_sample(100.0, sensors, capture_url="domain", idle_threshold_s=120.0)
    assert isinstance(s, Sample)
    assert s.ts == 100.0
    assert s.app.bundle_id == "com.google.Chrome"
    assert s.app.name == "Chrome"
    assert s.window_title == "Inbox"
    assert s.url == "mail.google.com"          # domain-only reduction
    assert s.is_idle is False


def test_build_sample_idle_flag():
    app = AppInfo(bundle_id="com.apple.Terminal", name="Terminal", pid=7)
    sensors = make_sensors(app=app, idle=200.0)
    s = _build_sample(5.0, sensors, idle_threshold_s=120.0)
    assert s.is_idle is True


def test_build_sample_capture_full_and_off():
    app = AppInfo(bundle_id="com.google.Chrome", name="Chrome", pid=1)
    sensors = make_sensors(app=app, url="https://x.test/a?b=c")
    full = _build_sample(0.0, sensors, capture_url="full")
    assert full.url == "https://x.test/a?b=c"
    off = _build_sample(0.0, sensors, capture_url="off")
    assert off.url is None


def test_build_sample_sensor_exception_degrades():
    def boom(*_a):
        raise RuntimeError("framework error")

    sensors = Sensors(
        frontmost=lambda: AppInfo(bundle_id="b", name="n", pid=2),
        window_title=boom, browser_url=boom, idle_seconds=boom,
    )
    s = _build_sample(1.0, sensors, capture_url="domain")
    assert s.app.bundle_id == "b"
    assert s.window_title is None
    assert s.url is None
    assert s.is_idle is False                  # idle degraded to 0.0 -> not idle


def test_build_sample_no_frontmost():
    sensors = make_sensors(app=AppInfo())      # all None
    s = _build_sample(0.0, sensors)
    assert s.app == AppInfo()
    assert s.window_title is None


# --- process_once writes a Segment to the DB -------------------------------
def test_process_one_iteration_writes_segment():
    conn = mem_conn()
    d = Daemon(Config())
    seg = FakeSegmenter()

    a = AppInfo(bundle_id="com.apple.Safari", name="Safari", pid=10)
    b = AppInfo(bundle_id="com.tinyspeck.slackmacgap", name="Slack", pid=11)

    # First sample opens a segment (key established) -> nothing closed yet.
    assert d.process_once(conn, seg, make_sensors(app=a), now=100.0) is None
    assert db.query_segments(conn, 0, 1e12) == []

    # Switching apps closes the prior Safari segment and writes it.
    closed = d.process_once(conn, seg, make_sensors(app=b), now=160.0)
    assert closed is not None
    assert closed.app_name == "Safari"

    rows = db.query_segments(conn, 0, 1e12)
    assert len(rows) == 1
    assert rows[0].app_bundle_id == "com.apple.Safari"
    assert rows[0].start_ts == 100.0 and rows[0].end_ts == 160.0
    conn.close()


def test_excluded_bundle_is_skipped():
    conn = mem_conn()
    d = Daemon(Config(excluded_bundles=["com.secret.app"]))
    seg = FakeSegmenter()
    secret = AppInfo(bundle_id="com.secret.app", name="Secret", pid=99)
    assert d.process_once(conn, seg, make_sensors(app=secret), now=1.0) is None
    assert db.query_segments(conn, 0, 1e12) == []
    conn.close()


def test_flush_writes_buffered_segments():
    conn = mem_conn()
    d = Daemon(Config())
    # Buffer two segments directly, then flush in one batch.
    d._pending = [
        Segment(start_ts=1, end_ts=2, app_name="A"),
        Segment(start_ts=2, end_ts=3, app_name="B"),
    ]
    assert d.flush(conn) == 2
    assert len(db.query_segments(conn, 0, 1e12)) == 2
    assert d.flush(conn) == 0                   # nothing left to write
    conn.close()


# --- import safety ---------------------------------------------------------
def test_daemon_constructs_without_mac_frameworks():
    """Daemon() and its helpers must work with no pyobjc / siblings present."""
    d = Daemon(Config())
    assert d.config.backstop_interval_s >= 1
    # pause/resume are pure state toggles.
    d.pause(); assert d._paused is True
    d.resume(); assert d._paused is False

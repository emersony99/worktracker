"""Tests for worktracker.segmenter — pure logic, runs anywhere."""
from __future__ import annotations

from worktracker.models import AppInfo, Sample
from worktracker.segmenter import Segmenter


def _sample(ts, bundle="com.app.a", name="App A", title="T1", url=None,
            idle=False):
    return Sample(
        ts=ts,
        app=AppInfo(bundle_id=bundle, name=name, pid=1),
        window_title=title,
        url=url,
        is_idle=idle,
    )


def test_first_sample_does_not_emit():
    seg = Segmenter()
    assert seg.feed(_sample(0.0)) is None


def test_merges_consecutive_same_key_and_extends_end_ts():
    seg = Segmenter()
    assert seg.feed(_sample(0.0)) is None
    assert seg.feed(_sample(2.0)) is None
    assert seg.feed(_sample(5.0)) is None
    out = seg.flush()
    assert out is not None
    assert out.start_ts == 0.0
    assert out.end_ts == 5.0
    assert out.duration == 5.0
    assert out.app_bundle_id == "com.app.a"
    assert out.app_name == "App A"
    assert out.window_title == "T1"
    assert out.is_idle is False


def test_key_change_closes_previous_with_boundaries():
    # min_seconds=0 so the focus is on boundaries, not the short-drop rule.
    seg = Segmenter(min_seconds=0.0)
    seg.feed(_sample(0.0, title="T1"))
    seg.feed(_sample(3.0, title="T1"))
    # Switching window title changes the key -> the T1 segment closes here.
    closed = seg.feed(_sample(7.0, title="T2"))
    assert closed is not None
    assert closed.window_title == "T1"
    assert closed.start_ts == 0.0
    # Previous segment ends at its own last-seen ts (3.0), not the new sample.
    assert closed.end_ts == 3.0
    # The new (T2) segment is now open and flushes with the new boundary.
    final = seg.flush()
    assert final is not None
    assert final.window_title == "T2"
    assert final.start_ts == 7.0
    assert final.end_ts == 7.0


def test_key_components_app_url_idle_each_trigger_a_boundary():
    # min_seconds=0 so single-sample segments survive and we test the key only.
    # bundle_id change
    seg = Segmenter(min_seconds=0.0)
    seg.feed(_sample(0.0, bundle="com.app.a"))
    closed = seg.feed(_sample(2.0, bundle="com.app.b"))
    assert closed is not None and closed.app_bundle_id == "com.app.a"

    # url change
    seg = Segmenter(min_seconds=0.0)
    seg.feed(_sample(0.0, url="example.com"))
    closed = seg.feed(_sample(2.0, url="other.com"))
    assert closed is not None and closed.url == "example.com"

    # idle flag change
    seg = Segmenter(min_seconds=0.0)
    seg.feed(_sample(0.0, idle=False))
    closed = seg.feed(_sample(2.0, idle=True))
    assert closed is not None and closed.is_idle is False


def test_short_segment_is_dropped_on_close():
    seg = Segmenter(min_seconds=1.0)
    seg.feed(_sample(0.0, title="T1"))
    # T1 spans 0.0..0.5 (0.5s < 1.0s) -> dropped when the key changes.
    closed = seg.feed(_sample(0.5, title="T2"))
    assert closed is None
    # But the long-running T2 segment still flushes normally.
    seg.feed(_sample(3.0, title="T2"))
    final = seg.flush()
    assert final is not None
    assert final.window_title == "T2"
    assert final.duration == 2.5


def test_segment_exactly_at_min_seconds_is_kept():
    seg = Segmenter(min_seconds=1.0)
    seg.feed(_sample(0.0, title="T1"))
    seg.feed(_sample(1.0, title="T1"))           # T1 now spans exactly 1.0s
    closed = seg.feed(_sample(2.0, title="T2"))  # duration == 1.0, not < 1.0
    assert closed is not None
    assert closed.window_title == "T1"
    assert closed.duration == 1.0


def test_flush_returns_none_when_empty():
    seg = Segmenter()
    assert seg.flush() is None


def test_flush_drops_short_final_segment():
    seg = Segmenter(min_seconds=2.0)
    seg.feed(_sample(0.0))
    seg.feed(_sample(0.5))  # only 0.5s of activity
    assert seg.flush() is None


def test_flush_clears_state_so_second_flush_is_none():
    seg = Segmenter()
    seg.feed(_sample(0.0))
    seg.feed(_sample(4.0))
    assert seg.flush() is not None
    assert seg.flush() is None


def test_idle_segment_is_preserved_with_flag_and_boundaries():
    seg = Segmenter()
    # active stretch
    seg.feed(_sample(0.0, idle=False))
    seg.feed(_sample(5.0, idle=False))
    # goes idle
    closed_active = seg.feed(_sample(10.0, idle=True))
    assert closed_active is not None
    assert closed_active.is_idle is False
    assert (closed_active.start_ts, closed_active.end_ts) == (0.0, 5.0)
    # idle stretch continues, then comes back active
    seg.feed(_sample(130.0, idle=True))
    closed_idle = seg.feed(_sample(140.0, idle=False))
    assert closed_idle is not None
    assert closed_idle.is_idle is True
    assert (closed_idle.start_ts, closed_idle.end_ts) == (10.0, 130.0)


def test_out_of_order_timestamp_does_not_move_end_backward():
    seg = Segmenter()
    seg.feed(_sample(0.0))
    seg.feed(_sample(5.0))
    seg.feed(_sample(3.0))  # stale/out-of-order sample for same key
    out = seg.flush()
    assert out is not None
    assert out.end_ts == 5.0


def test_full_sequence_merge_count_and_order():
    """An end-to-end synthetic stream: assert how many segments emerge."""
    seg = Segmenter(min_seconds=1.0)
    stream = [
        _sample(0.0, title="Editor"),
        _sample(2.0, title="Editor"),
        _sample(4.0, title="Editor"),   # Editor: 0..4
        _sample(6.0, title="Browser"),
        _sample(9.0, title="Browser"),  # Browser: 6..9
        _sample(12.0, title="Editor"),  # back to Editor: 12..15
        _sample(15.0, title="Editor"),
    ]
    emitted = [s for s in (seg.feed(x) for x in stream) if s is not None]
    final = seg.flush()
    if final is not None:
        emitted.append(final)

    titles = [s.window_title for s in emitted]
    assert titles == ["Editor", "Browser", "Editor"]
    spans = [(s.start_ts, s.end_ts) for s in emitted]
    assert spans == [(0.0, 4.0), (6.0, 9.0), (12.0, 15.0)]


def test_none_app_bundle_id_keys_consistently():
    seg = Segmenter()
    none_app = Sample(ts=0.0, app=AppInfo(), window_title=None, url=None)
    seg.feed(none_app)
    # Same all-None key -> merges, no emit.
    assert seg.feed(Sample(ts=3.0, app=AppInfo(), window_title=None,
                           url=None)) is None
    out = seg.flush()
    assert out is not None
    assert out.app_bundle_id is None
    assert (out.start_ts, out.end_ts) == (0.0, 3.0)

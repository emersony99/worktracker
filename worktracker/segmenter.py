"""Sampling -> segments. Pure logic, fully testable on Linux (no pyobjc).

The daemon feeds a stream of :class:`~worktracker.models.Sample` observations
into a :class:`Segmenter`. Consecutive samples that share the same *key* are
coalesced into a single :class:`~worktracker.models.Segment` whose ``end_ts`` is
extended to the latest sample's timestamp. This is the "intervals, not samples"
design (one row per consecutive run of identical app/title/url/idle) validated
in ``../docs/doc.md`` §5.

A *key* is ``(app.bundle_id, window_title, url, is_idle)``. When the key changes,
the open segment is closed (spanning ``start_ts`` .. last-seen ``ts``) and a new
one is opened from the changed sample. Closed segments shorter than
``min_seconds`` are dropped (returned as ``None``).
"""
from __future__ import annotations

from typing import Optional, Tuple

from .models import Sample, Segment

# (bundle_id, window_title, url, is_idle)
_Key = Tuple[Optional[str], Optional[str], Optional[str], bool]


class Segmenter:
    """Coalesce a stream of samples into continuous-activity segments.

    Usage::

        seg = Segmenter()
        for sample in stream:
            closed = seg.feed(sample)
            if closed is not None:
                db.insert_segment(conn, closed)
        final = seg.flush()
        if final is not None:
            db.insert_segment(conn, final)
    """

    def __init__(self, min_seconds: float = 1.0) -> None:
        self.min_seconds = min_seconds
        self._open: Optional[Segment] = None
        self._key: Optional[_Key] = None

    @staticmethod
    def _key_of(sample: Sample) -> _Key:
        bundle_id = sample.app.bundle_id if sample.app is not None else None
        return (bundle_id, sample.window_title, sample.url, sample.is_idle)

    @staticmethod
    def _segment_from(sample: Sample) -> Segment:
        app = sample.app
        return Segment(
            start_ts=sample.ts,
            end_ts=sample.ts,
            app_bundle_id=app.bundle_id if app is not None else None,
            app_name=app.name if app is not None else None,
            window_title=sample.window_title,
            url=sample.url,
            is_idle=sample.is_idle,
        )

    def feed(self, sample: Sample) -> Optional[Segment]:
        """Add a sample to the stream.

        Returns the just-closed :class:`Segment` when ``sample`` starts a new
        key (or ``None`` if that closed segment was shorter than
        ``min_seconds``). Returns ``None`` while the sample extends the open
        segment.
        """
        key = self._key_of(sample)

        if self._open is None:
            # First sample ever — open a segment, nothing to close.
            self._open = self._segment_from(sample)
            self._key = key
            return None

        if key == self._key:
            # Same activity — just extend the open segment to this timestamp.
            # Guard against out-of-order timestamps (never move end_ts backward).
            if sample.ts > self._open.end_ts:
                self._open.end_ts = sample.ts
            return None

        # Key changed: close the open segment (start_ts .. last-seen ts) and
        # open a fresh one starting at this sample.
        closed = self._open
        self._open = self._segment_from(sample)
        self._key = key
        if closed.duration < self.min_seconds:
            return None
        return closed

    def flush(self) -> Optional[Segment]:
        """Close and return the final open segment.

        Returns ``None`` if there is no open segment, or if it is shorter than
        ``min_seconds``. After calling, the segmenter holds no open segment.
        """
        closed = self._open
        self._open = None
        self._key = None
        if closed is None:
            return None
        if closed.duration < self.min_seconds:
            return None
        return closed

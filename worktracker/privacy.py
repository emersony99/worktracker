"""Privacy / data-portability helpers: export, wipe, and URL minimization.

Pure stdlib (``csv``, ``json``, ``urllib.parse``) so this imports on any OS.

- ``export_csv`` / ``export_json`` dump every row of the ``segments`` table
  (the source-of-truth) to a file the user owns.
- ``wipe`` clears all recorded activity (``segments`` + the rebuildable
  ``daily_rollup`` cache) but deliberately KEEPS the user's ``categories`` and
  ``rules`` so their configuration survives a data reset.
- ``domain_only`` reduces a URL to its bare hostname (privacy/power: store the
  domain, never the full URL — see docs/doc.md §1.6, §5).
"""
from __future__ import annotations

import csv
import json
import sqlite3
from urllib.parse import urlparse

# Column order for exports — mirrors the `segments` table (schema.sql).
_SEGMENT_COLUMNS = (
    "id",
    "start_ts",
    "end_ts",
    "app_bundle_id",
    "app_name",
    "window_title",
    "url",
    "is_idle",
    "category_id",
)


def _all_segments(conn: sqlite3.Connection) -> list[dict]:
    """Every segment row as a list of plain dicts, ordered by start time."""
    rows = conn.execute(
        f"SELECT {', '.join(_SEGMENT_COLUMNS)} FROM segments ORDER BY start_ts, id"
    ).fetchall()
    return [{col: r[col] for col in _SEGMENT_COLUMNS} for r in rows]


def export_csv(conn: sqlite3.Connection, out_path) -> None:
    """Write all segments to ``out_path`` as CSV (header + one row per segment)."""
    segments = _all_segments(conn)
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(_SEGMENT_COLUMNS))
        writer.writeheader()
        for seg in segments:
            writer.writerow(seg)


def export_json(conn: sqlite3.Connection, out_path) -> None:
    """Write all segments to ``out_path`` as a JSON list of objects."""
    segments = _all_segments(conn)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(segments, fh, indent=2)


def wipe(conn: sqlite3.Connection) -> None:
    """Delete all recorded activity (segments + daily_rollup).

    Categories and rules are intentionally preserved so the user keeps their
    configuration after clearing their tracked data.
    """
    conn.execute("DELETE FROM segments")
    conn.execute("DELETE FROM daily_rollup")
    conn.commit()


def domain_only(url) -> str:
    """Reduce a URL to its hostname. ``None`` / empty / unparseable -> ''.

    >>> domain_only("https://x.com/a?b")
    'x.com'
    """
    if not url:
        return ""
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        # No scheme (e.g. "x.com/a"): re-parse treating input as a netloc.
        host = urlparse("//" + url).hostname
    return host or ""

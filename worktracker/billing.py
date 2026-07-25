"""Billable-hours view for remote workers who invoice by the hour.

The dashboard answers "where did my time go"; this answers the different
question a contractor has to put on an invoice: "how many hours did I work,
when, and what is that worth". It is built entirely from the same `segments`
the tracker already records — no separate clock-in button to forget to press.

Definitions, chosen to be *defensible to a client*:

* **Billable time** is active (non-idle) time in a *work* category. Idle time
  and non-work categories (Browsing, Distraction) are never billed. This is the
  conservative reading: the number you can stand behind, not the flattering one.

* **Sessions** group that billable time into clock-in/clock-out blocks. Gaps up
  to ``session_gap_min`` (a coffee, a short idle) stay inside one session so the
  timesheet reads "09:14–12:30" instead of forty fragments — but the gap time
  itself is *not* added to the billable total. A session therefore reports both
  its span (first to last) and its smaller billable total; the invoice uses the
  billable total.

* **Rounding** (``billing_round_min``) is applied once per day to the day's
  billable total, matching how contracts are usually written (e.g. "rounded to
  the nearest 15 minutes"). 0 disables it.

Money is computed as ``billable_hours * hourly_rate`` and rounded to cents. All
amounts are display-only; nothing here talks to a payment system.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from . import db
from .aggregate import _day_bounds


@dataclass
class Session:
    """One clock-in/clock-out block of work on a given day."""
    start_ts: float
    end_ts: float
    billable_sec: int          # actual work time inside the block
    apps: list                 # apps worked in, most time first

    @property
    def span_sec(self) -> int:
        return int(round(self.end_ts - self.start_ts))


def _work_category_ids(conn) -> set:
    return {c.id for c in db.list_categories(conn) if c.is_work}


def round_seconds(seconds: float, increment_min: int) -> int:
    """Round ``seconds`` to the nearest ``increment_min`` minutes.

    Uses round-half-up so a client never sees time silently dropped at the .5
    boundary. ``increment_min <= 0`` returns the seconds unchanged.
    """
    if increment_min <= 0:
        return int(round(seconds))
    step = increment_min * 60
    return int((seconds + step / 2) // step) * step


def work_sessions(conn, date: str, *, gap_min: Optional[int] = None,
                  now: Optional[float] = None) -> list[Session]:
    """Billable work on ``date`` as clock-in/clock-out sessions.

    A new session starts whenever more than ``gap_min`` minutes of non-work or
    idle time separate two work segments. ``now`` clips the final session so an
    in-progress day does not bill into the future.
    """
    from . import config as _config

    if gap_min is None:
        gap_min = _config.load_config().session_gap_min
    gap_s = max(0, gap_min) * 60

    start, end = _day_bounds(date)
    if now is not None:
        end = min(end, now)
    work_ids = _work_category_ids(conn)

    sessions: list[Session] = []
    cur_start = cur_end = None
    cur_secs = 0.0
    cur_apps: dict = {}

    def _flush() -> None:
        nonlocal cur_start, cur_end, cur_secs, cur_apps
        if cur_start is not None and cur_secs > 0:
            apps = [a for a, _ in sorted(cur_apps.items(), key=lambda kv: -kv[1])]
            sessions.append(Session(cur_start, cur_end, int(round(cur_secs)),
                                    apps))
        cur_start = cur_end = None
        cur_secs = 0.0
        cur_apps = {}

    for seg in sorted(db.query_segments(conn, start, end),
                      key=lambda s: s.start_ts):
        lo = max(seg.start_ts, start)
        hi = min(seg.end_ts, end)
        if hi <= lo:
            continue
        billable = (not seg.is_idle) and seg.category_id in work_ids
        if not billable:
            continue
        if cur_end is not None and lo - cur_end > gap_s:
            _flush()
        cur_start = lo if cur_start is None else cur_start
        cur_end = hi if cur_end is None else max(cur_end, hi)
        cur_secs += hi - lo
        if seg.app_name:
            cur_apps[seg.app_name] = cur_apps.get(seg.app_name, 0.0) + (hi - lo)
    _flush()
    return sessions


def billable_day(conn, date: str, *, hourly_rate: Optional[float] = None,
                 round_min: Optional[int] = None, gap_min: Optional[int] = None,
                 currency: Optional[str] = None,
                 now: Optional[float] = None) -> dict:
    """Billing summary for one local day.

    Returns raw and rounded billable seconds, the resulting hours and amount,
    and the day's sessions. Config supplies any argument left as ``None``.
    """
    from . import config as _config

    cfg = _config.load_config()
    hourly_rate = cfg.hourly_rate if hourly_rate is None else hourly_rate
    round_min = cfg.billing_round_min if round_min is None else round_min
    currency = cfg.currency if currency is None else currency

    sessions = work_sessions(conn, date, gap_min=gap_min, now=now)
    raw = sum(s.billable_sec for s in sessions)
    billed = round_seconds(raw, round_min)
    hours = billed / 3600.0
    amount = round(hours * float(hourly_rate), 2)

    return {
        "date": date,
        "raw_sec": int(raw),
        "billable_sec": int(billed),
        "billable_hours": round(hours, 2),
        "amount": amount,
        "currency": currency,
        "hourly_rate": float(hourly_rate),
        "round_min": int(round_min),
        "session_count": len(sessions),
        "sessions": [{
            "start_ts": s.start_ts,
            "end_ts": s.end_ts,
            "start": datetime.fromtimestamp(s.start_ts).strftime("%H:%M"),
            "end": datetime.fromtimestamp(s.end_ts).strftime("%H:%M"),
            "billable_sec": s.billable_sec,
            "span_sec": s.span_sec,
            "apps": s.apps[:4],
        } for s in sessions],
    }


def timesheet(conn, start_date: str, end_date: str, *,
              hourly_rate: Optional[float] = None,
              round_min: Optional[int] = None, gap_min: Optional[int] = None,
              currency: Optional[str] = None,
              now: Optional[float] = None) -> dict:
    """Per-day billing rows for an inclusive date range, plus totals.

    This is the invoice: one line per worked day, the hours, and the amount,
    with a grand total. Days with no billable time are omitted.
    """
    d0 = datetime.strptime(start_date, "%Y-%m-%d").date()
    d1 = datetime.strptime(end_date, "%Y-%m-%d").date()
    if d1 < d0:
        d0, d1 = d1, d0

    rows = []
    total_sec = 0
    total_amount = 0.0
    day = d0
    while day <= d1:
        info = billable_day(conn, day.isoformat(), hourly_rate=hourly_rate,
                            round_min=round_min, gap_min=gap_min,
                            currency=currency, now=now)
        if info["billable_sec"] > 0:
            rows.append(info)
            total_sec += info["billable_sec"]
            total_amount += info["amount"]
        day += timedelta(days=1)

    hours = total_sec / 3600.0
    cfg_currency = rows[0]["currency"] if rows else (currency or "USD")
    rate = rows[0]["hourly_rate"] if rows else (hourly_rate or 0.0)
    return {
        "start_date": d0.isoformat(),
        "end_date": d1.isoformat(),
        "days": rows,
        "total_sec": int(total_sec),
        "total_hours": round(hours, 2),
        "total_amount": round(total_amount, 2),
        "currency": cfg_currency,
        "hourly_rate": float(rate),
        "worked_days": len(rows),
    }


def export_timesheet_csv(conn, start_date: str, end_date: str, out_path, *,
                         hourly_rate: Optional[float] = None,
                         round_min: Optional[int] = None,
                         gap_min: Optional[int] = None,
                         currency: Optional[str] = None,
                         now: Optional[float] = None) -> dict:
    """Write an invoice-ready CSV: one row per worked day + a TOTAL row.

    Returns the same summary dict as :func:`timesheet` so callers can report
    the total without recomputing.
    """
    import csv

    sheet = timesheet(conn, start_date, end_date, hourly_rate=hourly_rate,
                      round_min=round_min, gap_min=gap_min, currency=currency,
                      now=now)
    cur = sheet["currency"]
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Date", "Hours", "Sessions",
                    f"Rate ({cur})", f"Amount ({cur})"])
        for r in sheet["days"]:
            w.writerow([r["date"], f"{r['billable_hours']:.2f}",
                        r["session_count"], f"{r['hourly_rate']:.2f}",
                        f"{r['amount']:.2f}"])
        w.writerow(["TOTAL", f"{sheet['total_hours']:.2f}", "", "",
                    f"{sheet['total_amount']:.2f}"])
    return sheet

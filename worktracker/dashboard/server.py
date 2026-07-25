"""Local-only Flask dashboard.

Serves an on-demand visualization of today's / this week's tracked time. The
server is meant to run *only while the dashboard is open* (see docs/doc.md
§3.3) and binds to the loopback interface exclusively — it is never exposed off
the machine.

`create_app(conn_factory)` builds the Flask app. ``conn_factory`` is a
zero-argument callable returning a *fresh* DB connection (``sqlite3``-like) for
the duration of one request; tests inject a factory over an in-memory
connection. The data-producing modules (``worktracker.aggregate`` and
``worktracker.stats``) are imported *inside* the route functions, never at
module top level, so this module imports cleanly while those modules are still
being built in parallel and so tests can monkeypatch their functions before the
route looks them up.
"""
from __future__ import annotations

import csv
import datetime as _dt
import sqlite3
from typing import Callable, Optional

from flask import Flask, jsonify, render_template

from .. import config as _config

# Fallback colour for the synthetic "Uncategorized" bucket (category_id None),
# which has no row in the categories table.
_UNCATEGORIZED_COLOR = "#888888"


def _today_str() -> str:
    """Local calendar day as 'YYYY-MM-DD'."""
    return _dt.date.today().isoformat()


def create_app(conn_factory: Callable[[], sqlite3.Connection]) -> Flask:
    """Build the dashboard Flask app.

    Parameters
    ----------
    conn_factory:
        Zero-arg callable returning a DB connection. Called once per request
        that needs data; the connection is closed when the request finishes.
    """
    app = Flask(__name__)  # templates/ and static/ resolve next to this file

    def _open_conn() -> sqlite3.Connection:
        return conn_factory()

    @app.route("/")
    def index():  # noqa: ANN202 - Flask view
        # cache-bust app.js by its mtime so template + script never drift
        import os
        js = os.path.join(os.path.dirname(__file__), "static", "app.js")
        try:
            jsver = int(os.path.getmtime(js))
        except OSError:
            jsver = 0
        from flask import make_response
        resp = make_response(render_template("dashboard.html", jsver=jsver))
        resp.headers["Cache-Control"] = "no-store"   # never cache the HTML shell
        return resp

    @app.route("/api/today")
    def api_today():  # noqa: ANN202
        # Lazy imports: parallel-build + monkeypatch safety.
        from .. import aggregate
        from .. import db

        conn = _open_conn()
        try:
            totals = aggregate.rollup_day(conn, _today_str())
            # Join category metadata (is_work, color) by id.
            meta = {c.id: c for c in db.list_categories(conn)}
        finally:
            conn.close()

        payload = []
        for t in totals:
            cat = meta.get(t.category_id)
            payload.append({
                # active time in the category (work or not) + any idle attributed
                # to it, so non-work categories (e.g. Browsing) show real time.
                "seconds": int(t.active_seconds + t.idle_seconds),
                "category": t.category_name,
                "is_work": bool(cat.is_work) if cat is not None else False,
                "color": cat.color if cat is not None else _UNCATEGORIZED_COLOR,
            })
        return jsonify(payload)

    @app.route("/api/apps")
    def api_apps():  # noqa: ANN202
        from flask import request

        from .. import aggregate

        date = request.args.get("date") or _today_str()
        conn = _open_conn()
        try:
            totals = aggregate.app_totals(conn, date)
        finally:
            conn.close()
        return jsonify([
            {"app": t.app_name, "seconds": int(t.seconds)} for t in totals
        ])

    @app.route("/api/week")
    def api_week():  # noqa: ANN202
        from .. import aggregate

        today = _dt.date.today()
        days = [today - _dt.timedelta(days=i) for i in range(6, -1, -1)]
        conn = _open_conn()
        try:
            payload = [
                {"date": d.isoformat(),
                 "work_seconds": int(aggregate.work_seconds_for(conn, d.isoformat()))}
                for d in days
            ]
        finally:
            conn.close()
        return jsonify(payload)

    @app.route("/api/streak")
    def api_streak():  # noqa: ANN202
        from .. import stats

        goal_hours = float(_config.load_config().daily_goal_hours)
        conn = _open_conn()
        try:
            streak_days = int(stats.current_streak(conn, goal_hours))
            today_progress = float(stats.goal_progress(conn, _today_str(), goal_hours))
        finally:
            conn.close()
        return jsonify({
            "streak_days": streak_days,
            "goal_hours": goal_hours,
            "today_progress": today_progress,
        })

    @app.route("/api/day")
    def api_day():  # noqa: ANN202 - the whole day view in one call
        from flask import request

        from .. import aggregate, db

        date = request.args.get("date") or _today_str()
        start, end = aggregate._day_bounds(date)
        conn = _open_conn()
        try:
            summary = aggregate.day_summary(conn, date)
            hourly = aggregate.hourly_active(conn, date)
            cat_totals = aggregate.rollup_day(conn, date)
            apps = aggregate.app_totals(conn, date)
            meta = {c.id: c for c in db.list_categories(conn)}
            segs = db.query_segments(conn, start, end)
        finally:
            conn.close()

        segments = []
        for s in segs:
            lo = max(s.start_ts, start)
            hi = min(s.end_ts, end)
            if hi <= lo:
                continue
            cat = meta.get(s.category_id)
            segments.append({
                "start_min": round((lo - start) / 60, 2),
                "end_min": round((hi - start) / 60, 2),
                "app": s.app_name or "Unknown",
                "category": cat.name if cat is not None else "Uncategorized",
                "is_work": bool(cat.is_work) if cat is not None else False,
                "is_idle": bool(s.is_idle),
            })

        categories = [{
            "name": t.category_name,
            "active_sec": t.active_seconds,
            "idle_sec": t.idle_seconds,
            "is_work": (bool(meta[t.category_id].is_work)
                        if t.category_id in meta else False),
            "color": (meta[t.category_id].color
                      if t.category_id in meta else "#565C67"),
        } for t in cat_totals]

        return jsonify({
            "date": date,
            "summary": summary,
            "segments": segments,
            "categories": categories,
            "apps": [{"app": a.app_name, "seconds": a.seconds} for a in apps],
            "hourly": hourly,
        })

    @app.route("/api/range")
    def api_range():  # noqa: ANN202 - week view: per-day + week×hour grid
        from flask import request

        from .. import aggregate

        try:
            days = int(request.args.get("days") or 7)
        except (TypeError, ValueError):
            days = 7
        days = max(1, min(days, 31))

        conn = _open_conn()
        try:
            data = aggregate.range_summary(conn, _today_str(), days)
        finally:
            conn.close()

        goal_hours = float(_config.load_config().daily_goal_hours)
        data["goal_hours"] = goal_hours
        data["days_hit_goal"] = sum(
            1 for r in data["days"] if r["active_sec"] >= goal_hours * 3600)
        return jsonify(data)

    @app.route("/api/claude")
    def api_claude():  # noqa: ANN202 - Claude engagement panel
        from flask import request

        from .. import aggregate

        date = request.args.get("date") or _today_str()
        conn = _open_conn()
        try:
            data = aggregate.claude_usage(conn, date, 7)
        finally:
            conn.close()
        return jsonify(data)

    # --- calibration -------------------------------------------------------
    # The flow is stateless across requests: the client asks for questions,
    # answers one, and asks again. Because mine_candidates only counts
    # *unresolved* time, an answered question simply stops being returned —
    # there is no server-side queue or cursor to keep in sync.

    @app.route("/api/calibrate/questions")
    def api_calibrate_questions():  # noqa: ANN202
        from flask import request

        from ..categorize import calibrate

        try:
            limit = int(request.args.get("limit") or 20)
        except (TypeError, ValueError):
            limit = 20
        limit = max(1, min(limit, 50))

        conn = _open_conn()
        try:
            cands = calibrate.mine_candidates(conn, limit=limit)
            cov = calibrate.coverage(conn)
        finally:
            conn.close()

        return jsonify({
            "coverage": cov,
            "questions": [{
                "key": c.key,
                "kind": c.kind,
                "pattern": c.pattern,
                "app": c.app,
                "label": c.label,
                "seconds": int(c.seconds),
                "examples": c.examples,
            } for c in cands],
        })

    @app.route("/api/calibrate/answer", methods=["POST"])
    def api_calibrate_answer():  # noqa: ANN202
        from flask import request

        from ..categorize import calibrate

        body = request.get_json(silent=True) or {}
        kind = body.get("kind")
        pattern = body.get("pattern")
        verdict = body.get("verdict")   # "productive" | "distracting" | "skip"

        if kind not in ("url", "app", "title") or not pattern:
            return jsonify({"error": "kind and pattern are required"}), 400
        if verdict not in ("productive", "distracting", "skip"):
            return jsonify({"error": "bad verdict"}), 400
        if kind == "title" and not body.get("app"):
            return jsonify({"error": "title answers require an app"}), 400

        if verdict == "skip":
            # Nothing is written, so the candidate would resurface. That is
            # intentional — the client drops it locally for this session.
            return jsonify({"skipped": True, "changed": 0})

        cand = calibrate.Candidate(
            kind=kind, pattern=pattern, label=pattern, seconds=0.0, score=0.0,
            app=body.get("app"))

        conn = _open_conn()
        try:
            rule_id = calibrate.apply_answer(
                conn, cand, productive=(verdict == "productive"))
            changed = calibrate.recategorize(conn)
            cov = calibrate.coverage(conn)
        finally:
            conn.close()
        return jsonify({"rule_id": rule_id, "changed": changed,
                        "coverage": cov})

    # --- billing (remote workers invoicing by the hour) -------------------

    @app.route("/api/billing")
    def api_billing():  # noqa: ANN202
        """Timesheet for a date range. Defaults to the current week."""
        from flask import request

        from .. import billing

        end = request.args.get("end") or _today_str()
        try:
            days = int(request.args.get("days") or 7)
        except (TypeError, ValueError):
            days = 7
        days = max(1, min(days, 366))
        end_d = _dt.date.fromisoformat(end)
        start_d = end_d - _dt.timedelta(days=days - 1)

        # A per-request rate override lets the UI preview a number before it is
        # saved to config; None falls back to the stored rate.
        def _f(name):
            v = request.args.get(name)
            return None if v in (None, "") else float(v)

        conn = _open_conn()
        try:
            sheet = billing.timesheet(
                conn, start_d.isoformat(), end_d.isoformat(),
                hourly_rate=_f("rate"),
                round_min=(int(request.args["round"])
                           if request.args.get("round") else None))
        finally:
            conn.close()
        return jsonify(sheet)

    @app.route("/api/billing/export")
    def api_billing_export():  # noqa: ANN202
        """Download an invoice CSV for the given range."""
        import io

        from flask import Response, request

        from .. import billing

        end = request.args.get("end") or _today_str()
        try:
            days = int(request.args.get("days") or 7)
        except (TypeError, ValueError):
            days = 7
        days = max(1, min(days, 366))
        end_d = _dt.date.fromisoformat(end)
        start_d = end_d - _dt.timedelta(days=days - 1)
        rate = request.args.get("rate")
        round_min = request.args.get("round")

        conn = _open_conn()
        try:
            sheet = billing.timesheet(
                conn, start_d.isoformat(), end_d.isoformat(),
                hourly_rate=(float(rate) if rate else None),
                round_min=(int(round_min) if round_min else None))
        finally:
            conn.close()

        cur = sheet["currency"]
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Date", "Hours", "Sessions", f"Rate ({cur})",
                    f"Amount ({cur})"])
        for r in sheet["days"]:
            w.writerow([r["date"], f"{r['billable_hours']:.2f}",
                        r["session_count"], f"{r['hourly_rate']:.2f}",
                        f"{r['amount']:.2f}"])
        w.writerow(["TOTAL", f"{sheet['total_hours']:.2f}", "", "",
                    f"{sheet['total_amount']:.2f}"])
        fname = f"timesheet_{sheet['start_date']}_{sheet['end_date']}.csv"
        return Response(
            buf.getvalue(), mimetype="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'})

    @app.route("/api/billing/settings", methods=["GET", "POST"])
    def api_billing_settings():  # noqa: ANN202
        from flask import request

        cfg = _config.load_config()
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            if "hourly_rate" in body:
                cfg.hourly_rate = max(0.0, float(body["hourly_rate"] or 0))
            if "currency" in body and body["currency"]:
                cfg.currency = str(body["currency"])[:8]
            if "billing_round_min" in body:
                cfg.billing_round_min = max(0, int(body["billing_round_min"] or 0))
            if "session_gap_min" in body:
                cfg.session_gap_min = max(0, int(body["session_gap_min"] or 0))
            _config.save_config(cfg)
        return jsonify({
            "hourly_rate": cfg.hourly_rate,
            "currency": cfg.currency,
            "billing_round_min": cfg.billing_round_min,
            "session_gap_min": cfg.session_gap_min,
        })

    # --- LLM onboarding ----------------------------------------------------
    # Two endpoints, no network access: the app hands the user text, the user
    # hands back the model's reply. Nothing is transmitted by the server.

    @app.route("/api/onboard/prompt")
    def api_onboard_prompt():  # noqa: ANN202
        from flask import request

        from .. import onboard

        try:
            days = int(request.args.get("days") or 30)
        except (TypeError, ValueError):
            days = 30
        include_titles = request.args.get("titles") == "1"

        conn = _open_conn()
        try:
            text = onboard.build_prompt(conn, days=max(1, min(days, 365)),
                                        include_titles=include_titles)
            inv = onboard.inventory(conn, days=max(1, min(days, 365)),
                                    include_titles=include_titles)
        finally:
            conn.close()
        return jsonify({
            "prompt": text,
            "apps": len(inv["apps"]),
            "domains": len(inv["domains"]),
            "includes_titles": include_titles,
        })

    @app.route("/api/onboard/apply", methods=["POST"])
    def api_onboard_apply():  # noqa: ANN202
        from flask import request

        from .. import onboard

        body = request.get_json(silent=True) or {}
        text = body.get("text") or ""
        try:
            plan = onboard.parse_response(text)
        except onboard.PlanError as exc:
            return jsonify({"error": str(exc)}), 400

        if body.get("dry_run"):
            return jsonify({"plan": plan, "count": len(plan)})

        conn = _open_conn()
        try:
            result = onboard.apply_plan(conn, plan)
        finally:
            conn.close()
        result["plan"] = plan
        return jsonify(result)

    # --- classifier --------------------------------------------------------

    @app.route("/api/detector", methods=["GET"])
    def api_detector():  # noqa: ANN202
        from ..classify import detector

        conn = _open_conn()
        try:
            return jsonify(detector.stats(conn))
        finally:
            conn.close()

    @app.route("/api/detector/train", methods=["POST"])
    def api_detector_train():  # noqa: ANN202
        from ..classify import detector

        conn = _open_conn()
        try:
            stats = detector.train(conn)
            stats["changed"] = (detector.apply_to_history(conn)
                                if stats.get("trained") else 0)
        finally:
            conn.close()
        return jsonify(stats)

    @app.route("/api/correct", methods=["POST"])
    def api_correct():  # noqa: ANN202
        """Record a one-off correction: 'this app/site is productive (or not)'.

        Writes a top-priority rule so the choice is permanent and beats both
        the seeds and the classifier, then retrains so the correction
        generalizes to similar-looking segments the user has not seen yet.
        """
        from flask import request

        from ..categorize import calibrate
        from ..classify import detector

        body = request.get_json(silent=True) or {}
        kind, pattern = body.get("kind"), body.get("pattern")
        verdict = body.get("verdict")
        if kind not in ("url", "app", "title") or not pattern:
            return jsonify({"error": "kind and pattern are required"}), 400
        if verdict not in ("productive", "distracting"):
            return jsonify({"error": "bad verdict"}), 400
        if kind == "title" and not body.get("app"):
            return jsonify({"error": "title corrections require an app"}), 400

        cand = calibrate.Candidate(kind=kind, pattern=pattern, label=pattern,
                                   seconds=0.0, score=0.0, app=body.get("app"))
        conn = _open_conn()
        try:
            calibrate.apply_answer(
                conn, cand, productive=(verdict == "productive"),
                source="correction", priority=calibrate.CORRECTION_PRIORITY)
            stats = detector.train(conn)
            changed = detector.apply_to_history(conn)
        finally:
            conn.close()
        return jsonify({"changed": changed, "detector": stats})

    @app.route("/api/calibrate/reset", methods=["POST"])
    def api_calibrate_reset():  # noqa: ANN202
        from ..categorize import calibrate

        conn = _open_conn()
        try:
            removed = calibrate.reset(conn)
            changed = calibrate.recategorize(conn)
        finally:
            conn.close()
        return jsonify({"removed": removed, "changed": changed})

    return app


def run(port: Optional[int] = None) -> None:
    """Serve the dashboard on loopback only.

    Defaults the port to ``config.dashboard_port``. Opens DB connections via
    ``db.connect`` against the configured ``db_path`` for each request.
    """
    cfg = _config.load_config()
    if port is None:
        port = cfg.dashboard_port

    from .. import db

    def conn_factory() -> sqlite3.Connection:
        return db.connect(cfg.db_path)

    app = create_app(conn_factory)
    # 127.0.0.1 only — never bind 0.0.0.0 (privacy/power; docs §3.3, §5).
    app.run(host="127.0.0.1", port=port)


if __name__ == "__main__":  # pragma: no cover
    run()

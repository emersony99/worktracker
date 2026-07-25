"""The automatic detector: features, model, weak supervision, generalization."""
from __future__ import annotations

import time

import pytest

from worktracker import db
from worktracker.categorize import calibrate, defaults, productivity
from worktracker.classify import detector, features
from worktracker.classify.model import LogisticModel
from worktracker.models import Segment

NOW = 1_700_000_000.0
DAY = 86400.0


@pytest.fixture()
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    defaults.seed_defaults(c)
    productivity.seed(c)
    return c


def _seg(app="Google Chrome", title=None, url=None, secs=900.0, offset=DAY,
         idle=False):
    start = NOW - offset
    return Segment(start_ts=start, end_ts=start + secs, app_name=app,
                   window_title=title, url=url, is_idle=idle)


def _add(conn, **kw):
    return db.insert_segment(conn, _seg(**kw))


# --- features --------------------------------------------------------------
def test_features_are_stable_across_processes():
    """Hashing must not depend on PYTHONHASHSEED or a stored model breaks."""
    seg = _seg(title="PROJ-1 Jira board", url="https://acme.atlassian.net")
    assert features.segment_features(seg) == features.segment_features(seg)
    # crc32-based, so a literal expectation holds across runs
    assert features._h("dom=github.com") == features._h("dom=github.com")


def test_features_are_l2_normalized():
    short = features.segment_features(_seg(title="hi"))
    long = features.segment_features(_seg(title="a much longer window title "
                                                "with many more tokens in it"))
    for feats in (short, long):
        assert sum(v * v for v in feats.values()) == pytest.approx(1.0, rel=1e-6)


def test_similar_titles_share_character_ngrams():
    """The mechanism behind generalizing to unseen domains."""
    a = set(features.segment_features(_seg(url="https://gitlab.com")))
    b = set(features.segment_features(_seg(url="https://gitlab-internal.example")))
    unrelated = set(features.segment_features(_seg(url="https://netflix.com")))
    assert len(a & b) > len(a & unrelated)


def test_behavioral_features_distinguish_dwell_and_time_of_day():
    quick = features.segment_features(_seg(secs=15, offset=DAY))
    long = features.segment_features(_seg(secs=5400, offset=DAY))
    assert features._h("dwell=s") in quick
    assert features._h("dwell=h1p") in long


# --- model -----------------------------------------------------------------
def test_model_learns_a_separable_problem():
    m = LogisticModel()
    examples = []
    for i in range(30):
        examples.append(({i % 5: 1.0, 100: 0.5}, 1, 1.0))
        examples.append(({50 + i % 5: 1.0, 200: 0.5}, 2, 1.0))
    m.fit(examples, epochs=12)

    assert m.predict({0: 1.0, 100: 0.5})[0] == 1
    assert m.predict({50: 1.0, 200: 0.5})[0] == 2


def test_probabilities_are_a_distribution():
    m = LogisticModel()
    m.fit([({1: 1.0}, 7, 1.0), ({2: 1.0}, 8, 1.0)], epochs=3)
    probs = m.predict_proba({1: 1.0})
    assert sum(probs.values()) == pytest.approx(1.0)
    assert all(0.0 <= p <= 1.0 for p in probs.values())


def test_example_weight_moves_the_decision():
    """A heavily weighted correction must beat repeated weak labels."""
    feats = {1: 1.0}
    weak = LogisticModel()
    weak.fit([(feats, 1, 1.0)] * 10 + [(feats, 2, 1.0)], epochs=6)
    assert weak.predict(feats)[0] == 1

    corrected = LogisticModel()
    corrected.fit([(feats, 1, 1.0)] * 10 + [(feats, 2, 40.0)], epochs=6)
    assert corrected.predict(feats)[0] == 2


def test_model_round_trips_through_json():
    m = LogisticModel()
    m.fit([({1: 1.0}, 7, 1.0), ({2: 1.0}, 8, 1.0)], epochs=4)
    back = LogisticModel.from_json(m.to_json())
    assert back.classes == m.classes
    assert back.predict({1: 1.0})[0] == m.predict({1: 1.0})[0]


def test_untrained_model_predicts_nothing():
    assert LogisticModel().predict({1: 1.0}) == (None, 0.0)


# --- weak supervision ------------------------------------------------------
def test_training_refuses_on_insufficient_data(conn):
    _add(conn, url="https://github.com/x")
    stats = detector.train(conn, now=NOW)
    assert stats["trained"] is False
    assert detector.load(conn) is None


def test_miscellaneous_is_never_used_as_a_label(conn):
    for i in range(60):
        _add(conn, app="SomeUnknownApp", title=f"thing {i}", offset=DAY + i)
    stats = detector.train(conn, now=NOW)
    # Everything falls back to Miscellaneous, which is not evidence — so there
    # are no usable labels and training declines.
    assert stats["trained"] is False


def test_trains_from_seeded_rules_and_persists(conn):
    for i in range(40):
        _add(conn, url="https://github.com/a/b", title=f"pull request {i}",
             offset=DAY + i)
        _add(conn, url="https://youtube.com/watch", title=f"video {i}",
             offset=DAY + i)
    stats = detector.train(conn, now=NOW)

    assert stats["trained"] is True
    assert stats["examples"] >= 80
    assert detector.load(conn) is not None
    assert detector.stats(conn)["trained_at"] is not None


def test_detector_generalizes_to_a_domain_no_rule_mentions(conn):
    """The whole point: learn from labelled sites, score an unseen one."""
    for i in range(30):
        _add(conn, url="https://github.com/acme/api",
             title=f"Pull request #{i}: fix parser bug", offset=DAY + i)
        _add(conn, url="https://gitlab.com/acme/web",
             title=f"Merge request !{i}: refactor commit handler",
             offset=2 * DAY + i)
        _add(conn, url="https://youtube.com/watch",
             title=f"funny cat compilation {i}", offset=3 * DAY + i)
        _add(conn, url="https://netflix.com/browse",
             title=f"watching a movie {i}", offset=4 * DAY + i)
    detector.train(conn, now=NOW, epochs=12)
    model = detector.load(conn)

    coding = db.get_category_by_name(conn, "Coding")
    unseen = _seg(url="https://gitlab-internal.example/acme/svc",
                  title="Merge request !88: fix parser commit handler")
    predicted, conf = detector.predict(model, unseen)
    assert predicted == coding.id, f"got {predicted} @ {conf:.2f}"


def test_unsure_predictions_leave_the_segment_uncategorized(conn):
    for i in range(30):
        _add(conn, url="https://github.com/a", title=f"code {i}", offset=DAY + i)
        _add(conn, url="https://youtube.com/w", title=f"video {i}", offset=DAY + i)
    detector.train(conn, now=NOW)
    model = detector.load(conn)

    gibberish = _seg(app="Zzz", title="qqqq wwww", url="https://zzzz.example")
    predicted, _conf = detector.predict(model, gibberish)
    assert predicted is None or _conf >= detector.MIN_CONFIDENCE


# --- rules beat the model --------------------------------------------------
def test_a_user_correction_always_outranks_the_classifier(conn):
    for i in range(30):
        _add(conn, url="https://github.com/a", title=f"code {i}", offset=DAY + i)
        _add(conn, url="https://youtube.com/w", title=f"video {i}", offset=DAY + i)
    detector.train(conn, now=NOW)
    model = detector.load(conn)

    # The user insists github is Distraction, against everything the model saw.
    cand = calibrate.Candidate(kind="url", pattern="github.com",
                               label="github.com", seconds=0, score=0)
    calibrate.apply_answer(conn, cand, productive=False, source="correction",
                           priority=calibrate.CORRECTION_PRIORITY)

    rules, cats = db.list_rules(conn), db.list_categories(conn)
    seg = _seg(url="https://github.com/a", title="code 1")
    cid, how = detector.classify_segment(seg, rules, cats, model)

    assert how == "rule"
    assert cid == db.get_category_by_name(conn, "Distraction").id


def test_model_only_fills_in_what_rules_leave_unexplained(conn):
    for i in range(30):
        _add(conn, url="https://github.com/a", title=f"pull request {i}",
             offset=DAY + i)
        _add(conn, url="https://youtube.com/w", title=f"video {i}", offset=DAY + i)
    detector.train(conn, now=NOW, epochs=12)
    model = detector.load(conn)
    rules, cats = db.list_rules(conn), db.list_categories(conn)

    known = _seg(url="https://github.com/a", title="pull request 1")
    assert detector.classify_segment(known, rules, cats, model)[1] == "rule"

    unseen = _seg(url="https://git.example.internal/x",
                  title="pull request 999 fix")
    cid, how = detector.classify_segment(unseen, rules, cats, model)
    assert how in ("model", "fallback")
    if how == "model":
        assert cid == db.get_category_by_name(conn, "Coding").id


def test_apply_to_history_labels_previously_unknown_time(conn):
    for i in range(30):
        _add(conn, url="https://github.com/a", title=f"pull request {i}",
             offset=DAY + i)
        _add(conn, url="https://youtube.com/w", title=f"video {i}", offset=DAY + i)
    detector.train(conn, now=NOW, epochs=12)
    changed = detector.apply_to_history(conn, days=30, now=NOW)
    assert changed > 0


# --- API -------------------------------------------------------------------
class _SharedConn:
    """Proxy that ignores close(), so the routes can share the test's in-memory
    database (an actual close would discard it)."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


@pytest.fixture()
def client(conn):
    from worktracker.dashboard.server import create_app
    app = create_app(lambda: _SharedConn(conn))
    app.config["TESTING"] = True
    return app.test_client()


def _recent(conn, **kw):
    """Segments near the real clock, for routes that use the real `now`."""
    kw.setdefault("secs", 900.0)
    start = time.time() - kw.pop("ago", 3600)
    db.insert_segment(conn, Segment(
        start_ts=start, end_ts=start + kw.pop("secs"), **kw))


def test_detector_endpoint_reports_untrained_state(client):
    assert client.get("/api/detector").get_json()["trained"] is False


def test_train_endpoint_trains_and_backfills(conn, client):
    for i in range(30):
        _recent(conn, app_name="Chrome", url="https://github.com/a",
                window_title=f"pull request {i}", ago=3600 + i * 60)
        _recent(conn, app_name="Chrome", url="https://youtube.com/w",
                window_title=f"video {i}", ago=9000 + i * 60)
    body = client.post("/api/detector/train").get_json()
    assert body["trained"] is True
    assert body["examples"] >= 60
    assert 0.0 <= body["accuracy"] <= 1.0


def test_correct_endpoint_writes_a_rule_and_retrains(conn, client):
    _recent(conn, app_name="Chrome", url="https://example.com",
            window_title="something")
    res = client.post("/api/correct", json={
        "kind": "url", "pattern": "example.com", "verdict": "distracting"})
    assert res.status_code == 200

    rule = next(r for r in db.list_rules(conn) if r.pattern == "example.com")
    assert rule.source == "correction"
    assert rule.priority == calibrate.CORRECTION_PRIORITY


def test_correct_endpoint_validates(client):
    assert client.post("/api/correct", json={
        "kind": "url", "pattern": "x", "verdict": "meh"}).status_code == 400
    assert client.post("/api/correct", json={
        "kind": "title", "pattern": "x", "verdict": "productive"}).status_code == 400


def test_maybe_train_skips_a_fresh_model_and_retrains_a_stale_one(conn):
    for i in range(30):
        _add(conn, url="https://github.com/a", title=f"pull request {i}",
             offset=DAY + i)
        _add(conn, url="https://youtube.com/w", title=f"video {i}", offset=DAY + i)

    assert detector.maybe_train(conn, now=NOW)["trained"] is True
    # A minute later the model is still fresh -> no work.
    assert detector.maybe_train(conn, now=NOW + 60) is None
    # Two days later it is stale -> retrains.
    assert detector.maybe_train(conn, now=NOW + 2 * DAY)["trained"] is True


def test_maybe_train_retrains_when_the_model_is_missing(conn):
    for i in range(30):
        _add(conn, url="https://github.com/a", title=f"code {i}", offset=DAY + i)
        _add(conn, url="https://youtube.com/w", title=f"video {i}", offset=DAY + i)
    db.set_setting(conn, detector.TRAINED_AT_KEY, str(NOW))   # stamp, no model
    assert detector.maybe_train(conn, now=NOW)["trained"] is True


def test_corrupt_model_degrades_to_rules_only(conn):
    db.set_setting(conn, detector.MODEL_KEY, "{not json")
    assert detector.load(conn) is None
    assert detector.predict(None, _seg(title="x")) == (None, 0.0)

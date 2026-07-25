"""The automatic detector: weak supervision -> trained model -> silent fill-in.

The user never answers questions here. Labels come from three automatic
sources, in descending order of trustworthiness:

1. **Corrections** (rules with source 'correction' / 'calibration') — the user
   said so explicitly. Weighted heavily, so a handful of clicks visibly bends
   the model.
2. **Seed rules** — the shipped keyword lists in ``defaults`` /
   ``productivity``. They label a chunk of history for free.
3. Nothing else. Time no rule matches stays *unlabelled* and is what the model
   is for; inventing labels for it would just teach the model its own guesses.

The payoff is generalisation: the rules label ``github.com`` and
``stackoverflow.com``, and the model learns that ``gitlab-internal.example``
with a title full of commit-ish n-grams belongs with them — something no
keyword list can do without someone adding the keyword.

Predictions are gated on confidence *and* margin. Below either threshold the
segment stays Uncategorized, because a tracker that honestly reports unknown
time is more useful than one that quietly guesses (see docs/doc.md on trust).
Rules always win over the model, so an explicit user correction can never be
overridden by a learned weight.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from .. import db
from ..models import Segment
from . import features
from .model import LogisticModel

# Settings keys — the model lives in the DB so there is no extra file to keep
# in sync with it, and it travels with a backup of the database.
MODEL_KEY = "classifier_model"
TRAINED_AT_KEY = "classifier_trained_at"
STATS_KEY = "classifier_stats"

# A prediction must clear both bars, or the segment stays Uncategorized.
MIN_CONFIDENCE = 0.65
MIN_MARGIN = 0.15

# Label weights by provenance. A user correction is worth ~40 weak labels.
WEIGHT_CORRECTION = 40.0
WEIGHT_SEED = 1.0

_CORRECTION_SOURCES = ("correction", "calibration")
_MIN_EXAMPLES = 40          # below this, a model would be noise
_MIN_CLASSES = 2


def _weak_labels(conn, *, days: int, now: Optional[float] = None):
    """Yield ``(Segment, label, weight)`` for every rule-labelled segment.

    Runs the *rule engine* over history rather than reading stored
    category_ids, so a freshly added correction re-labels the past
    immediately and the model retrains against it.
    """
    from ..categorize import engine

    end = datetime.now().timestamp() if now is None else now
    start = end - days * 86400

    rules = db.list_rules(conn)
    cats = db.list_categories(conn)
    # Which categories did a *user-authored* rule produce? Those examples get
    # the heavy weight.
    trusted_cats = {r.category_id for r in rules
                    if getattr(r, "source", "manual") in _CORRECTION_SOURCES}
    # The Miscellaneous fallback is not evidence of anything — exclude it, or
    # the model learns to predict "Miscellaneous" for everything unmatched.
    misc = db.get_category_by_name(conn, "Miscellaneous")
    misc_id = misc.id if misc is not None else None

    for seg in db.query_segments(conn, start, end):
        if seg.is_idle or seg.duration <= 0:
            continue
        label = engine.categorize(seg, rules, cats)
        if label is None or label == misc_id:
            continue
        weight = WEIGHT_CORRECTION if label in trusted_cats else WEIGHT_SEED
        yield seg, label, weight


def train(conn, *, days: int = 60, epochs: int = 8,
          now: Optional[float] = None) -> dict:
    """Train on weak labels and persist the model. Returns a stats dict.

    Safe to call on an empty or tiny database: with too few examples or only
    one distinct class it stores nothing and reports ``trained: False``, and
    ``predict`` then falls back to leaving segments uncategorized.
    """
    examples = [(features.segment_features(seg), label, weight)
                for seg, label, weight in _weak_labels(conn, days=days, now=now)]

    distinct = {label for _, label, _ in examples}
    if len(examples) < _MIN_EXAMPLES or len(distinct) < _MIN_CLASSES:
        stats = {"trained": False, "examples": len(examples),
                 "classes": len(distinct)}
        db.set_setting(conn, STATS_KEY, _dumps(stats))
        return stats

    model = LogisticModel()
    model.fit(examples, epochs=epochs)

    db.set_setting(conn, MODEL_KEY, model.to_json())
    db.set_setting(conn, TRAINED_AT_KEY,
                   str(datetime.now().timestamp() if now is None else now))

    stats = {
        "trained": True,
        "examples": len(examples),
        "classes": len(distinct),
        "weights": len(model),
        "accuracy": round(_holdout_accuracy(examples, epochs), 3),
    }
    db.set_setting(conn, STATS_KEY, _dumps(stats))
    return stats


def _holdout_accuracy(examples: list, epochs: int) -> float:
    """Train on 80% / score the rest, so the reported number means something.

    Deterministic split by position after a fixed-seed shuffle. This is a
    sanity number for the dashboard, not a research metric.
    """
    import random

    if len(examples) < 20:
        return 0.0
    data = list(examples)
    random.Random(12345).shuffle(data)
    cut = int(len(data) * 0.8)
    train_set, test_set = data[:cut], data[cut:]
    if not test_set or len({l for _, l, _ in train_set}) < 2:
        return 0.0

    m = LogisticModel()
    m.fit(train_set, epochs=epochs)
    hits = sum(1 for feats, label, _ in test_set if m.predict(feats)[0] == label)
    return hits / len(test_set)


RETRAIN_AFTER_S = 24 * 3600


def maybe_train(conn, *, max_age_s: float = RETRAIN_AFTER_S,
                now: Optional[float] = None) -> Optional[dict]:
    """Train only if the stored model is missing or stale. Returns stats, or
    None if the existing model was still fresh.

    This is what makes the detector automatic: the daemon calls it at startup,
    so the model keeps up with changing habits (and with any corrections made
    since) without the user ever asking for a retrain.
    """
    ts = now if now is not None else datetime.now().timestamp()
    trained_at = db.get_setting(conn, TRAINED_AT_KEY)
    if trained_at and db.get_setting(conn, MODEL_KEY):
        try:
            if ts - float(trained_at) < max_age_s:
                return None
        except ValueError:      # unparseable timestamp: treat as stale
            pass
    return train(conn, now=now)


def load(conn) -> Optional[LogisticModel]:
    """The stored model, or None if it has never trained successfully."""
    blob = db.get_setting(conn, MODEL_KEY)
    if not blob:
        return None
    try:
        return LogisticModel.from_json(blob)
    except (ValueError, KeyError):   # corrupt blob: behave as if untrained
        return None


def predict(model: Optional[LogisticModel], seg: Segment) -> tuple[Optional[int], float]:
    """Confidence-gated prediction: ``(category_id, probability)``.

    Returns ``(None, confidence)`` when the model is unsure, so the caller can
    leave the segment uncategorized while still reporting how close it was.
    """
    if model is None or not model.classes:
        return None, 0.0
    probs = model.predict_proba(features.segment_features(seg))
    if not probs:
        return None, 0.0
    ranked = sorted(probs.items(), key=lambda kv: -kv[1])
    (best, p_best) = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    if p_best < MIN_CONFIDENCE or (p_best - runner_up) < MIN_MARGIN:
        return None, p_best
    return best, p_best


def classify_segment(seg: Segment, rules, categories,
                     model: Optional[LogisticModel]) -> tuple[Optional[int], str]:
    """The full decision for one segment: ``(category_id, how)``.

    Rules first — an explicit rule, especially a user correction, must never be
    overridden by a learned weight. The model only fills in what the rules
    leave unexplained, and only when it is confident.
    """
    from ..categorize import engine

    misc_name = engine._MISC_CATEGORY_NAME
    misc_id = next((c.id for c in categories if c.name == misc_name), None)

    rule_hit = engine.categorize(seg, rules, categories)
    if rule_hit is not None and rule_hit != misc_id:
        return rule_hit, "rule"

    predicted, _conf = predict(model, seg)
    if predicted is not None:
        return predicted, "model"
    return rule_hit, "fallback"     # Miscellaneous or None


def apply_to_history(conn, *, days: int = 30,
                     now: Optional[float] = None) -> int:
    """Re-decide every recent segment with rules + model. Returns changes."""
    from ..categorize import calibrate

    end = datetime.now().timestamp() if now is None else now
    start = end - days * 86400

    rules = db.list_rules(conn)
    cats = db.list_categories(conn)
    model = load(conn)

    changed = 0
    for seg in db.query_segments(conn, start, end):
        if seg.is_idle:
            continue
        new_id, _how = classify_segment(seg, rules, cats, model)
        if new_id != seg.category_id:
            db.update_segment_category(conn, seg.id, new_id)
            changed += 1

    calibrate._clear_rollups(conn, start, end)
    return changed


def stats(conn) -> dict:
    """Last training run's stats, for the dashboard readout."""
    raw = db.get_setting(conn, STATS_KEY)
    out = _loads(raw) if raw else {"trained": False}
    trained_at = db.get_setting(conn, TRAINED_AT_KEY)
    out["trained_at"] = float(trained_at) if trained_at else None
    return out


def _dumps(obj) -> str:
    import json
    return json.dumps(obj, separators=(",", ":"))


def _loads(blob: str) -> dict:
    import json
    try:
        return json.loads(blob)
    except ValueError:
        return {"trained": False}

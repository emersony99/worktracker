"""Multinomial logistic regression with sparse weights — pure stdlib.

Small enough to train on a phone, let alone a Mac: weights live in a dict keyed
by (class, feature index), so the model only stores buckets it has actually
seen. A model trained on a month of segments is typically 50–200KB of JSON.

Training is plain SGD on the softmax cross-entropy with L2 decay, a handful of
epochs over a few thousand rows — well under a second. Per-example weights let
a user correction count for far more than a rule-derived weak label, which is
the whole personalisation mechanism.

Deliberately *not* a neural net or an LLM: window titles are short strings of
entity names, so a linear model over character n-grams is at the accuracy
ceiling for this input while costing microseconds and no dependencies.
"""
from __future__ import annotations

import json
import math
from typing import Iterable, Optional

# Guards against a single confident-but-wrong update blowing up the weights.
_MAX_LOGIT = 30.0


class LogisticModel:
    """Sparse multinomial logistic regression over hashed features."""

    def __init__(self, classes: Optional[list[int]] = None,
                 lr: float = 0.5, l2: float = 1e-6):
        self.classes: list[int] = list(classes or [])
        self.lr = lr
        self.l2 = l2
        # (class_index, feature_index) -> weight
        self.w: dict[tuple[int, int], float] = {}

    # --- inference ---------------------------------------------------------
    def _scores(self, feats: dict[int, float]) -> list[float]:
        out = []
        for ci in range(len(self.classes)):
            s = 0.0
            for fi, v in feats.items():
                s += self.w.get((ci, fi), 0.0) * v
            out.append(max(-_MAX_LOGIT, min(_MAX_LOGIT, s)))
        return out

    def predict_proba(self, feats: dict[int, float]) -> dict[int, float]:
        """Class id -> probability. Empty if the model has no classes yet."""
        if not self.classes:
            return {}
        scores = self._scores(feats)
        top = max(scores)
        exps = [math.exp(s - top) for s in scores]
        total = sum(exps) or 1.0
        return {c: e / total for c, e in zip(self.classes, exps)}

    def predict(self, feats: dict[int, float]) -> tuple[Optional[int], float]:
        """Best (class_id, probability), or (None, 0.0) for an empty model."""
        probs = self.predict_proba(feats)
        if not probs:
            return None, 0.0
        cid = max(probs, key=lambda k: probs[k])
        return cid, probs[cid]

    # --- training ----------------------------------------------------------
    def partial_fit(self, feats: dict[int, float], label: int,
                    weight: float = 1.0) -> None:
        """One SGD step. Unknown labels extend the class list automatically."""
        if label not in self.classes:
            self.classes.append(label)
        probs = self.predict_proba(feats)
        li = self.classes.index(label)
        for ci, c in enumerate(self.classes):
            # d(cross-entropy)/d(score_c) = p_c - 1[c == label]
            grad = probs.get(c, 0.0) - (1.0 if ci == li else 0.0)
            if grad == 0.0:
                continue
            step = self.lr * weight * grad
            for fi, v in feats.items():
                key = (ci, fi)
                cur = self.w.get(key, 0.0)
                new = cur - step * v - self.l2 * cur
                if abs(new) < 1e-9:
                    self.w.pop(key, None)      # keep the model sparse
                else:
                    self.w[key] = new

    def fit(self, examples: Iterable[tuple[dict[int, float], int, float]], *,
            epochs: int = 8, seed: int = 0) -> None:
        """Train from scratch over ``(features, label, weight)`` triples.

        The example order is shuffled per epoch with a fixed seed, so training
        is deterministic (tests depend on this) without the order of rows
        coming out of SQLite biasing the result.
        """
        import random

        data = list(examples)
        self.w.clear()
        self.classes = sorted({label for _, label, _ in data})
        rng = random.Random(seed)
        for epoch in range(epochs):
            rng.shuffle(data)
            # Decay the step size so later epochs refine rather than thrash.
            base = self.lr
            self.lr = base / (1.0 + epoch)
            try:
                for feats, label, weight in data:
                    self.partial_fit(feats, label, weight)
            finally:
                self.lr = base

    # --- persistence -------------------------------------------------------
    def to_json(self) -> str:
        # Weights keyed "classindex:featureindex" so the dict survives JSON.
        return json.dumps({
            "classes": self.classes,
            "lr": self.lr,
            "l2": self.l2,
            "w": {f"{ci}:{fi}": round(v, 6) for (ci, fi), v in self.w.items()},
        }, separators=(",", ":"))

    @classmethod
    def from_json(cls, blob: str) -> "LogisticModel":
        data = json.loads(blob)
        m = cls(classes=data.get("classes") or [],
                lr=data.get("lr", 0.5), l2=data.get("l2", 1e-6))
        for key, v in (data.get("w") or {}).items():
            ci, fi = key.split(":")
            m.w[(int(ci), int(fi))] = float(v)
        return m

    def __len__(self) -> int:
        return len(self.w)

"""Feature extraction for the segment classifier — pure stdlib.

Turns a Segment into a sparse {feature_index: value} vector using the hashing
trick, so there is no vocabulary to build, store, or keep in sync with the
model. An unseen domain simply hashes into the same space as everything else,
which is what lets the model score sites the keyword lists never mention.

Two families of features, both cheap:

* **Surface** — app name, URL domain (and its parts), title word unigrams and
  bigrams, plus character 4-grams of the title. The char n-grams are what make
  ``gitlab-internal.example`` look like the other git time even though no token
  matches exactly.
* **Behavioural** — how the time was *spent* rather than what it was: dwell
  length, hour of day, weekday/weekend. Distraction and focus have genuinely
  different shapes here (short repeated dwells late at night vs. long
  uninterrupted blocks), and these features cost nothing to compute because
  ``segments`` already stores the timestamps.

Feature values are 1.0 (presence). Vectors are L2-normalised by the caller so
a long window title cannot outweigh a short one purely by having more tokens.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from ..models import Segment

# 2**18 buckets. Collisions are rare enough at this vocabulary size to be
# harmless, and weights are stored sparsely so the dimension costs nothing
# until a bucket is actually used.
DIM = 1 << 18

_WORD_RE = re.compile(r"[a-z0-9]+")
_MAX_TITLE_CHARS = 120      # cap work per segment; titles are short anyway


def _h(s: str) -> int:
    """Stable bucket index for a feature string.

    Uses zlib.crc32 rather than hash() because Python randomises string hashing
    per process — a model trained in one run must featurize identically in the
    next.
    """
    from zlib import crc32
    return crc32(s.encode("utf-8")) % DIM


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def domain_of(url: Optional[str]) -> Optional[str]:
    """Registrable-ish domain, shared with the calibrate flow's definition."""
    if not url:
        return None
    from ..categorize.calibrate import _domain
    return _domain(url)


def _dwell_bucket(seconds: float) -> str:
    """Coarse log-ish buckets. Exact seconds would overfit; the signal is
    'glance' vs 'sat with it', not 47s vs 52s."""
    for edge, name in ((30, "s"), (120, "m1"), (600, "m10"),
                       (1800, "m30"), (3600, "h1")):
        if seconds < edge:
            return name
    return "h1p"


def segment_features(seg: Segment) -> dict[int, float]:
    """Sparse feature vector for one segment."""
    feats: dict[int, float] = {}

    def add(name: str, value: float = 1.0) -> None:
        feats[_h(name)] = feats.get(_h(name), 0.0) + value

    # --- surface: app -------------------------------------------------------
    if seg.app_name:
        app = seg.app_name.lower()
        add("app=" + app)
        for w in _words(app):
            add("appw=" + w)

    # --- surface: url -------------------------------------------------------
    dom = domain_of(seg.url)
    if dom:
        add("dom=" + dom)
        for part in dom.split("."):
            add("domp=" + part)
        # Char n-grams over the domain too, not just the title: an unseen host
        # like `gitlab-internal.example` shares no whole token with
        # `gitlab.com`, but plenty of 4-grams. This is what lets the model
        # place a domain the keyword lists have never heard of.
        for i in range(len(dom) - 3):
            add("dc=" + dom[i:i + 4])
    if seg.url:
        # Path tokens carry real signal: /pull/, /issues/, /watch, /shorts.
        path = seg.url.split("/", 3)[3] if seg.url.count("/") >= 3 else ""
        for w in _words(path)[:8]:
            add("path=" + w)

    # --- surface: title -----------------------------------------------------
    if seg.window_title:
        title = seg.window_title[:_MAX_TITLE_CHARS].lower()
        ws = _words(title)
        for w in ws:
            add("tw=" + w)
        for a, b in zip(ws, ws[1:]):
            add("tb=" + a + "_" + b)
        # char 4-grams over the whitespace-collapsed title
        squashed = " ".join(ws)
        for i in range(len(squashed) - 3):
            add("tc=" + squashed[i:i + 4])

    # --- behavioural --------------------------------------------------------
    add("dwell=" + _dwell_bucket(seg.duration))
    try:
        dt = datetime.fromtimestamp(seg.start_ts)
        add("hour=%d" % dt.hour)
        add("part=" + ("night" if dt.hour < 6 else "morn" if dt.hour < 12
                       else "aft" if dt.hour < 18 else "eve"))
        add("wknd=%d" % (1 if dt.weekday() >= 5 else 0))
    except (ValueError, OSError, OverflowError):  # pragma: no cover - defensive
        pass

    add("bias")
    return _l2(feats)


def _l2(feats: dict[int, float]) -> dict[int, float]:
    """L2-normalise so segments with long titles don't dominate training."""
    norm = sum(v * v for v in feats.values()) ** 0.5
    if norm <= 0:
        return feats
    return {k: v / norm for k, v in feats.items()}

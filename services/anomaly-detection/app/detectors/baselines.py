"""
Tier 1 statistical detectors (Phase 3, recommended path step 1).

Every detector looks at one feature of one service: the current value and a
rolling history of earlier *normal* windows. Each returns either None (no
opinion: not enough data) or a Vote with a z-like score; a vote "fires" when
the score passes the detector's own threshold. Only unusually HIGH values
are considered anomalous (errors, latency, CPU ...).
"""

from dataclasses import dataclass, field
from statistics import mean, median, pstdev
from typing import Optional


@dataclass
class Vote:
    detector: str
    feature: str
    fired: bool
    score: float                 # z-like magnitude (how unusual)
    threshold: float
    baseline: Optional[float] = None
    observed: Optional[float] = None
    detail: dict = field(default_factory=dict)


def _clean(values):
    return [float(v) for v in values if v is not None]


def _effective_spread(spread, floor):
    return max(spread, floor, 1e-9)


class ZScoreDetector:
    """Rolling z-score: (x - mean) / std of the rolling baseline."""

    name = "zscore"

    def __init__(self, k=3.0):
        self.k = k

    def vote(self, feature, current, history, floor):
        history = _clean(history)
        if current is None or len(history) < 2:
            return None
        mu = mean(history)
        sigma = _effective_spread(pstdev(history), floor)
        z = (current - mu) / sigma
        return Vote(self.name, feature, z >= self.k, round(z, 3), self.k, round(mu, 4), current,
                    {"std": round(pstdev(history), 4)})


class MADDetector:
    """Modified z-score using the median and median absolute deviation."""

    name = "mad"

    def __init__(self, k=3.5):
        self.k = k

    def vote(self, feature, current, history, floor):
        history = _clean(history)
        if current is None or len(history) < 2:
            return None
        med = median(history)
        mad = median([abs(v - med) for v in history])
        sigma = _effective_spread(1.4826 * mad, floor)
        z = (current - med) / sigma
        return Vote(self.name, feature, z >= self.k, round(z, 3), self.k, round(med, 4), current,
                    {"mad": round(mad, 4)})


class EWMADetector:
    """
    EWMA control chart. The EWMA statistic is run over the history and the
    current value; it fires when it crosses mu + L * sigma * sqrt(a / (2 - a)).
    Good at gradual drift (slow latency creep).
    """

    name = "ewma"

    def __init__(self, alpha=0.3, L=3.0):
        self.alpha = alpha
        self.L = L

    def vote(self, feature, current, history, floor):
        history = _clean(history)
        if current is None or len(history) < 2:
            return None
        mu = mean(history)
        sigma = _effective_spread(pstdev(history), floor)
        z_stat = history[0]
        for value in history[1:] + [current]:
            z_stat = self.alpha * value + (1 - self.alpha) * z_stat
        limit_sigma = sigma * (self.alpha / (2 - self.alpha)) ** 0.5
        score = (z_stat - mu) / limit_sigma
        return Vote(self.name, feature, score >= self.L, round(score, 3), self.L, round(mu, 4), current,
                    {"ewma": round(z_stat, 4), "ucl": round(mu + self.L * limit_sigma, 4)})


class RateOfChangeDetector:
    """Flags a jump between consecutive windows relative to normal spread."""

    name = "roc"

    def __init__(self, k=4.0):
        self.k = k

    def vote(self, feature, current, history, floor, previous=None):
        history = _clean(history)
        if current is None or previous is None or len(history) < 2:
            return None
        diffs = [abs(b - a) for a, b in zip(history, history[1:])]
        spread = _effective_spread(pstdev(diffs) if len(diffs) > 1 else 0.0, floor)
        jump = (current - previous) / spread
        return Vote(self.name, feature, jump >= self.k, round(jump, 3), self.k, round(previous, 4), current,
                    {"previous": previous})


class ThresholdDetector:
    """
    Absolute safety-net rules with minimum counts, e.g. error rate above 20 %
    with at least 5 requests. Independent of the learned baseline, so it
    also works during warm-up and when the baseline is polluted.
    """

    name = "threshold"

    def __init__(self, thresholds):
        self.thresholds = thresholds or {}

    def vote(self, feature, current, history=None, floor=None):
        limit = self.thresholds.get(feature)
        if limit is None or current is None:
            return None
        score = current / limit if limit else 0.0
        return Vote(self.name, feature, current >= limit, round(score, 3), 1.0, limit, current)

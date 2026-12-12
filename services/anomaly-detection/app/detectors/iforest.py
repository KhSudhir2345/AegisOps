"""
Tier 2: Isolation Forest on the multivariate window features of a service.

One model per service, trained only on windows the ensemble judged normal
(so injected faults do not leak into the model). Contributions are explained
as the robust deviation of each feature from its baseline median, which is
cheap and easy to read (the plan's alternative to SHAP).
"""

import logging
from statistics import median

import numpy as np
from sklearn.ensemble import IsolationForest

log = logging.getLogger(__name__)

IFOREST_FEATURES = [
    "server_error_rate",
    "error_log_count",
    "latency_p95_ms",
    "latency_p99_ms",
    "timeout_count",
    "downstream_error_count",
    "db_error_count",
    "cpu_cores",
    "request_rate",
    "new_template_count",
    "server_error_rate_delta",
    "latency_p95_ms_delta",
]


class IsolationForestDetector:

    name = "iforest"

    def __init__(self, min_training_windows=30, retrain_every=20, contamination=0.02,
                 n_estimators=150, random_state=42, floors=None):
        self.min_training_windows = min_training_windows
        self.retrain_every = retrain_every
        self.contamination = contamination
        self.n_estimators = n_estimators
        self.random_state = random_state
        self.floors = floors or {}
        self.models = {}           # service -> (model, medians, spreads)
        self.since_training = {}   # service -> windows since last fit

    @staticmethod
    def _vector(features, medians):
        row = []
        for name in IFOREST_FEATURES:
            value = features.get(name)
            if value is None:
                value = medians.get(name, 0.0)
            row.append(float(value))
        return row

    def _fit(self, service, history):
        medians, spreads = {}, {}
        for name in IFOREST_FEATURES:
            values = [h.get(name) for h in history if h.get(name) is not None]
            medians[name] = median(values) if values else 0.0
            mad = median([abs(v - medians[name]) for v in values]) if values else 0.0
            spreads[name] = max(1.4826 * mad, self.floors.get(name.replace("_delta", ""), 0.0), 1e-6)

        matrix = np.array([self._vector(h, medians) for h in history])
        model = IsolationForest(
            n_estimators=self.n_estimators,
            contamination=self.contamination,
            random_state=self.random_state,
        ).fit(matrix)
        self.models[service] = (model, medians, spreads)
        self.since_training[service] = 0

    def vote(self, service, features, normal_history):
        """normal_history: list of feature dicts from normal windows."""
        if len(normal_history) < self.min_training_windows:
            return None

        if service not in self.models or self.since_training.get(service, 0) >= self.retrain_every:
            try:
                self._fit(service, normal_history)
            except ValueError as error:
                log.warning("Isolation Forest training failed for %s: %s", service, error)
                return None

        self.since_training[service] = self.since_training.get(service, 0) + 1
        model, medians, spreads = self.models[service]

        x = np.array([self._vector(features, medians)])
        decision = float(model.decision_function(x)[0])   # < 0 => outlier
        fired = decision < 0

        deviations = {}
        for name in IFOREST_FEATURES:
            value = features.get(name)
            if value is None:
                continue
            z = (float(value) - medians[name]) / spreads[name]
            if z >= 2.0:
                deviations[name] = round(z, 2)

        # Map decision function to an anomaly score in [0, 1].
        score = round(float(1 / (1 + np.exp(decision * 20))), 3)

        return {
            "detector": self.name,
            "fired": fired,
            "decision": round(decision, 4),
            "score": score,
            "contributing_features": dict(sorted(deviations.items(), key=lambda kv: -kv[1])[:5]),
            "baseline": {k: round(medians[k], 4) for k in deviations},
        }

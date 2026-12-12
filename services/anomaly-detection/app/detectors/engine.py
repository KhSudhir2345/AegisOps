"""
Detection engine: runs every detector over each service window and combines
them into anomaly events (ensemble with noise controls).

Noise controls
  * minimum counts: rate features need >= N requests, latency >= M requests,
    count features >= K events before any detector may fire;
  * agreement: an anomaly needs >= 2 detectors, or the absolute threshold rule;
  * persistence: N consecutive anomalous windows raise the severity;
  * clean baseline: anomalous windows are excluded from future baselines
    (until a level shift persists long enough to become the new normal).

The same engine is used live (app.main) and offline (evaluation replay), so
every method is scored on exactly the same feature dataset.
"""

import uuid
from collections import defaultdict, deque
from statistics import median

from app.detectors.baselines import (
    EWMADetector, MADDetector, RateOfChangeDetector, ThresholdDetector, ZScoreDetector,
)
from app.detectors.iforest import IsolationForestDetector
from app.processing.feature_pipeline import MONITORED_FEATURES

SEVERITIES = ["low", "medium", "high", "critical"]
RATE_FEATURES = {"server_error_rate"}
LATENCY_FEATURES = {"latency_p95_ms", "latency_p99_ms"}
COUNT_FEATURES = {"error_log_count", "timeout_count", "downstream_error_count",
                  "db_error_count", "new_template_count"}
STATISTICAL = ["zscore", "mad", "ewma", "roc"]
ALL_DETECTORS = STATISTICAL + ["threshold", "iforest"]


class DetectionEngine:

    def __init__(self, config, detectors_enabled=None):
        self.cfg = config
        self.floors = config.get("std_floor", {})
        self.min_change = config.get("min_change", {})
        self.history_windows = config.get("history_windows", 80)
        self.min_history = config.get("min_history", 12)
        self.min_req_rates = config.get("min_requests_for_rates", 5)
        self.min_req_latency = config.get("min_requests_for_latency", 3)
        self.min_events = config.get("min_event_count", 3)
        self.consecutive_for_escalation = config.get("consecutive_for_escalation", 2)
        self.min_agree = config.get("min_detectors_agree", 2)
        self.release_after = config.get("release_baseline_after", 40)

        self.enabled = set(detectors_enabled or ALL_DETECTORS)

        self.stat = {
            "zscore": ZScoreDetector(config.get("zscore_k", 3.0)),
            "mad": MADDetector(config.get("mad_k", 3.5)),
            "ewma": EWMADetector(config.get("ewma_alpha", 0.3), config.get("ewma_L", 3.0)),
            "roc": RateOfChangeDetector(config.get("roc_k", 4.0)),
        }
        self.threshold = ThresholdDetector(config.get("thresholds", {}))

        ifc = config.get("iforest", {})
        self.iforest = IsolationForestDetector(
            min_training_windows=ifc.get("min_training_windows", 30),
            retrain_every=ifc.get("retrain_every", 20),
            contamination=ifc.get("contamination", 0.02),
            n_estimators=ifc.get("n_estimators", 150),
            floors=self.floors,
        ) if ifc.get("enabled", True) and "iforest" in self.enabled else None

        self.history = defaultdict(lambda: deque(maxlen=self.history_windows * 2))
        self.consecutive = defaultdict(int)

    # ------------------------------------------------------------------

    def load_history(self, stored_records):
        """Warm start from stored records (oldest first)."""
        for record in stored_records:
            detection = record.get("detection") or {}
            self.history[record["service"]].append(
                (record.get("features", {}), bool(detection.get("anomalous")))
            )

    def _eligible(self, feature, value, features):
        if value is None:
            return False
        requests = features.get("request_count") or 0
        if feature in RATE_FEATURES:
            return requests >= self.min_req_rates
        if feature in LATENCY_FEATURES:
            return requests >= self.min_req_latency
        if feature in COUNT_FEATURES:
            return value >= self.min_events
        return True

    # ------------------------------------------------------------------

    def evaluate_service(self, record):
        service = record["service"]
        features = record.get("features", {})
        history = self.history[service]
        normal = [f for f, anomalous in history if not anomalous][-self.history_windows:]
        previous = history[-1][0] if history else None

        votes = defaultdict(dict)        # detector -> {feature: score}
        baseline, observed = {}, {}

        for feature in MONITORED_FEATURES:
            value = features.get(feature)
            if not self._eligible(feature, value, features):
                continue
            floor = self.floors.get(feature, 0.0)
            hist_values = [f.get(feature) for f in normal]

            clean_hist = [v for v in hist_values if v is not None]
            reference = median(clean_hist) if clean_hist else 0.0
            significant = value - reference >= self.min_change.get(feature, 0.0)

            if len(normal) >= self.min_history and significant:
                for name in STATISTICAL:
                    if name not in self.enabled:
                        continue
                    if name == "roc":
                        vote = self.stat[name].vote(feature, value, hist_values, floor,
                                                    previous.get(feature) if previous else None)
                    else:
                        vote = self.stat[name].vote(feature, value, hist_values, floor)
                    if vote and vote.fired:
                        votes[name][feature] = vote.score
            if clean_hist:
                baseline[feature] = round(reference, 4)

            if "threshold" in self.enabled:
                vote = self.threshold.vote(feature, value)
                if vote and vote.fired:
                    votes["threshold"][feature] = vote.score

            observed[feature] = value

        iforest_result = None
        if self.iforest is not None:
            iforest_result = self.iforest.vote(service, features, normal)
            # Only count high-side deviations (e.g. ignore a traffic drop).
            significant = {
                name: z for name, z in (iforest_result or {}).get("contributing_features", {}).items()
                if features.get(name) is not None and name in iforest_result["baseline"]
                and features[name] - iforest_result["baseline"][name] >= self.min_change.get(name.replace("_delta", ""), 0.0)
            }
            if iforest_result:
                iforest_result["contributing_features"] = significant
            if iforest_result and iforest_result["fired"] and significant:
                votes["iforest"] = dict(iforest_result["contributing_features"])
                for name, value in iforest_result["baseline"].items():
                    baseline.setdefault(name, value)
                    observed.setdefault(name, features.get(name))

        fired = sorted(votes)
        candidate = len(fired) >= self.min_agree or "threshold" in fired

        self.consecutive[service] = self.consecutive[service] + 1 if candidate else 0
        streak = self.consecutive[service]

        if candidate:
            level = 1 if len(fired) <= 2 else 2
            if streak >= self.consecutive_for_escalation:
                level += 1
            severity = SEVERITIES[min(level, 3)]
        else:
            severity = "low" if fired else "normal"

        # Contribution of each feature: strongest z-like score of any detector.
        contributing = {}
        for detector, feats in votes.items():
            for feature, score in feats.items():
                if detector == "threshold":
                    continue
                contributing[feature] = max(contributing.get(feature, 0.0), round(float(score), 2))
        for feature, score in votes.get("threshold", {}).items():
            contributing.setdefault(feature, round(float(score), 2))

        available = len([d for d in ALL_DETECTORS if d in self.enabled and
                         (d != "iforest" or self.iforest is not None)])
        max_z = max([abs(s) for d, f in votes.items() if d != "threshold" for s in f.values()] or [0.0])
        score = round(min(1.0, 0.6 * len(fired) / max(available, 1) + 0.4 * min(1.0, max_z / 10)
                          + (0.15 if "threshold" in fired else 0.0)), 3)

        # Clean-baseline rule (release a persistent level shift eventually).
        anomalous_for_baseline = candidate and streak <= self.release_after
        history.append((features, anomalous_for_baseline))

        result = {
            "service": service,
            "window_start": record["window_start"],
            "window_end": record["window_end"],
            "anomalous": candidate,
            "severity": severity,
            "score": score,
            "detectors_fired": fired,
            "detector_votes": {d: dict(f) for d, f in votes.items()},
            "consecutive_windows": streak,
            "warming_up": len(normal) < self.min_history,
        }

        event = None
        if candidate:
            context = record.get("context", {})
            event = {
                "anomaly_id": f"ANM-{uuid.uuid4().hex[:12]}",
                "service": service,
                "platform": record.get("platform"),
                "window_start": record["window_start"],
                "window_end": record["window_end"],
                "detector": "ensemble",
                "detectors": fired,
                "score": score,
                "severity": severity,
                "consecutive_windows": streak,
                "contributing_features": dict(sorted(contributing.items(), key=lambda kv: -kv[1])),
                "baseline": {k: baseline.get(k) for k in contributing},
                "observed": {k: observed.get(k, features.get(k)) for k in contributing},
                "detector_votes": result["detector_votes"],
                "iforest": iforest_result,
                "supporting_data": {
                    "request_count": features.get("request_count"),
                    "server_error_count": features.get("server_error_count"),
                    "event_type_counts": context.get("event_type_counts", {}),
                    "downstream_errors_by_target": context.get("downstream_errors_by_target", {}),
                    "pods": context.get("pods", {}),
                    "versions": context.get("versions", []),
                    "new_templates": context.get("new_templates", []),
                },
            }
        return result, event

    def process(self, records):
        results, events = [], []
        for record in records:
            result, event = self.evaluate_service(record)
            results.append(result)
            if event:
                events.append(event)
        return results, events

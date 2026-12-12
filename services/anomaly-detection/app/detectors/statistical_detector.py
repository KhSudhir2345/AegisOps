from collections import defaultdict
from datetime import datetime


class StatisticalAnomalyDetector:

    # Features where unusually high values are suspicious.
    MONITORED_FEATURES = [
        "http_error_rate_logs",
        "log_error_rate",
        "avg_response_time_ms",
        "p95_response_time_ms",
        "cpu_cores",
        "memory_usage_bytes",
    ]

    def __init__(
        self,
        feature_store,
        history_minutes=10,
        min_history=5,
        warning_threshold=2.0,
        anomaly_threshold=3.0,
    ):

        self.feature_store = feature_store
        self.history_minutes = history_minutes
        self.min_history = min_history
        self.warning_threshold = warning_threshold
        self.anomaly_threshold = anomaly_threshold

    # --------------------------------------------------
    # 1. Group historical records by service
    # --------------------------------------------------

    @staticmethod
    def group_by_service(records):

        grouped = defaultdict(list)

        for record in records:
            grouped[record["service"]].append(record)

        for service in grouped:
            grouped[service].sort(
                key=lambda record: record["window_end"]
            )

        return grouped

    # --------------------------------------------------
    # 2. Calculate historical statistics
    # --------------------------------------------------

    @staticmethod
    def calculate_baseline(values):

        if not values:
            return None

        mean = sum(values) / len(values)

        variance = sum(
            (value - mean) ** 2
            for value in values
        ) / len(values)

        standard_deviation = variance ** 0.5

        return {
            "mean": mean,
            "std": standard_deviation,
        }

    # --------------------------------------------------
    # 3. Calculate Z-score
    # --------------------------------------------------

    @staticmethod
    def calculate_z_score(current_value, mean, std):

        if std == 0:

            if current_value == mean:
                return 0.0

            # A change from a historically constant value
            # is treated as an extremely unusual observation.
            return float("inf") if current_value > mean else float("-inf")

        return (current_value - mean) / std

    # --------------------------------------------------
    # 4. Evaluate one feature
    # --------------------------------------------------

    def evaluate_feature(self, feature_name, current_value, history):

        # Ignore missing or invalid observations.
        if current_value is None:
            return None

        try:
            current_value = float(current_value)
            history = [
                float(value)
                for value in history
                if value is not None
            ]
        except (TypeError, ValueError):
            return None

        if len(history) < self.min_history:
            return {
                "status": "insufficient_history",
                "history_count": len(history),
            }

        baseline = self.calculate_baseline(history)

        mean = baseline["mean"]
        std = baseline["std"]

        z_score = self.calculate_z_score(
            current_value,
            mean,
            std,
        )

        # We currently focus on unusually high values.
        if z_score >= self.anomaly_threshold:
            severity = "critical"

        elif z_score >= self.warning_threshold:
            severity = "warning"

        else:
            severity = "normal"

        # Detect sudden changes relative to the baseline.
        percentage_change = None

        if mean != 0:
            percentage_change = (
                (current_value - mean) / abs(mean)
            ) * 100

        return {
            "status": severity,
            "current_value": current_value,
            "historical_mean": round(mean, 4),
            "historical_std": round(std, 4),
            "z_score": (
                round(z_score, 4)
                if z_score != float("inf")
                and z_score != float("-inf")
                else str(z_score)
            ),
            "percentage_change": (
                round(percentage_change, 2)
                if percentage_change is not None
                else None
            ),
            "history_count": len(history),
        }

    # --------------------------------------------------
    # 5. Analyze the latest observation for each service
    # --------------------------------------------------

    def detect(self):

        records = self.feature_store.get_recent_features(
            minutes=self.history_minutes
        )

        grouped_records = self.group_by_service(records)

        anomaly_events = []
        service_results = []

        for service, service_records in grouped_records.items():

            if len(service_records) < 1:
                continue

            # Latest observation is the one being evaluated.
            current_record = service_records[-1]

            # All earlier observations form the baseline.
            historical_records = service_records[:-1]

            current_features = current_record.get(
                "features", {}
            )

            feature_results = {}

            for feature_name in self.MONITORED_FEATURES:

                current_value = current_features.get(
                    feature_name
                )

                historical_values = [
                    record.get("features", {}).get(feature_name)
                    for record in historical_records
                ]

                # For HTTP error rate, avoid evaluating tiny
                # samples that can produce misleading percentages.
                if feature_name == "http_error_rate_logs":

                    request_count = current_features.get(
                        "http_request_count", 0
                    )

                    if request_count < 5:
                        feature_results[feature_name] = {
                            "status": "insufficient_events",
                            "request_count": request_count,
                        }
                        continue

                result = self.evaluate_feature(
                    feature_name,
                    current_value,
                    historical_values,
                )

                if result is not None:
                    feature_results[feature_name] = result

            # Collect abnormal features.
            abnormal_features = {
                name: result
                for name, result in feature_results.items()
                if result.get("status") in (
                    "warning",
                    "critical",
                )
            }

            service_severity = "normal"

            if any(
                result["status"] == "critical"
                for result in abnormal_features.values()
            ):
                service_severity = "critical"

            elif abnormal_features:
                service_severity = "warning"

            service_result = {
                "service": service,
                "window_start": current_record.get(
                    "window_start"
                ),
                "window_end": current_record.get(
                    "window_end"
                ),
                "severity": service_severity,
                "features": feature_results,
            }

            service_results.append(service_result)

            # Generate an event only when an anomaly exists.
            if abnormal_features:

                anomaly_events.append({
                    "service": service,
                    "window_start": current_record.get(
                        "window_start"
                    ),
                    "window_end": current_record.get(
                        "window_end"
                    ),
                    "detector": "statistical",
                    "severity": service_severity,
                    "contributing_features": abnormal_features,
                })

        return {
            "analyzed_services": len(service_results),
            "anomaly_count": len(anomaly_events),
            "service_results": service_results,
            "anomaly_events": anomaly_events,
        }

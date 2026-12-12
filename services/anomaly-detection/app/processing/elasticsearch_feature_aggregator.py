from datetime import datetime, timedelta, timezone

import numpy as np

from app.collectors.elasticsearch_collector import ElasticsearchCollector


APPLICATION_SERVICES = [
    "api-gateway",
    "user-service",
    "product-service",
    "order-service",
    "payment-service",
    "notification-service",
]


class ElasticsearchFeatureAggregator:

    def __init__(self, collector=None, window_seconds=30):

        self.collector = collector or ElasticsearchCollector()
        self.window_seconds = window_seconds

    # -------------------------------------------------
    # 1. Determine the most recent completed time window
    # -------------------------------------------------

    def get_time_window(self):

        now = datetime.now(timezone.utc)

        current_timestamp = int(now.timestamp())

        window_end_timestamp = (
            current_timestamp // self.window_seconds
        ) * self.window_seconds

        window_end = datetime.fromtimestamp(
            window_end_timestamp,
            timezone.utc
        )

        window_start = window_end - timedelta(
            seconds=self.window_seconds
        )

        return window_start, window_end

    # -------------------------------------------------
    # 2. Identify whether a log represents an HTTP request
    # -------------------------------------------------

    @staticmethod
    def is_http_request(log):

        return any([
            log.get("request_id") is not None,
            log.get("method") is not None,
            log.get("status_code") is not None,
            log.get("response_time") is not None,
        ])

    # -------------------------------------------------
    # 3. Calculate features for one service
    # -------------------------------------------------

    def calculate_service_features(self, service, logs):

        total_logs = len(logs)

        error_count = 0
        warning_count = 0
        info_count = 0
        debug_count = 0
        trace_count = 0
        unknown_count = 0

        http_request_count = 0
        http_error_count = 0

        response_times = []

        status_class_counts = {
            "2xx": 0,
            "3xx": 0,
            "4xx": 0,
            "5xx": 0,
            "other": 0
        }

        for log in logs:

            level = log.get("level", "unknown")

            if level in ("error", "fatal"):
                error_count += 1

            elif level == "warn":
                warning_count += 1

            elif level == "info":
                info_count += 1

            elif level == "debug":
                debug_count += 1

            elif level == "trace":
                trace_count += 1

            else:
                unknown_count += 1

            if not self.is_http_request(log):
                continue

            http_request_count += 1

            status_code = log.get("status_code")

            if status_code is not None:

                try:
                    status_code = int(status_code)

                    status_class = f"{status_code // 100}xx"

                    if status_class in status_class_counts:
                        status_class_counts[status_class] += 1
                    else:
                        status_class_counts["other"] += 1

                    if status_code >= 400:
                        http_error_count += 1

                except (TypeError, ValueError):
                    pass

            response_time = log.get("response_time")

            if response_time is not None:

                try:
                    response_time = float(response_time)

                    if np.isfinite(response_time) and response_time >= 0:
                        response_times.append(response_time)

                except (TypeError, ValueError):
                    pass

        error_rate = (
            error_count / total_logs
            if total_logs > 0 else 0.0
        )

        http_error_rate = (
            http_error_count / http_request_count
            if http_request_count > 0 else 0.0
        )

        avg_response_time = (
            float(np.mean(response_times))
            if response_times else None
        )

        p95_response_time = (
            float(np.percentile(response_times, 95))
            if response_times else None
        )

        return {

            "service": service,

            "total_log_count": total_logs,

            "error_count": error_count,
            "warning_count": warning_count,
            "info_count": info_count,
            "debug_count": debug_count,
            "trace_count": trace_count,
            "unknown_count": unknown_count,

            "error_rate": round(error_rate, 4),

            "http_request_count": http_request_count,
            "http_error_count": http_error_count,
            "http_error_rate": round(http_error_rate, 4),

            "avg_response_time_ms": (
                round(avg_response_time, 3)
                if avg_response_time is not None else None
            ),

            "p95_response_time_ms": (
                round(p95_response_time, 3)
                if p95_response_time is not None else None
            ),

            "status_class_counts": status_class_counts,

            "log_level_counts": {
                "error": error_count,
                "warning": warning_count,
                "info": info_count,
                "debug": debug_count,
                "trace": trace_count,
                "unknown": unknown_count
            }
        }

    # -------------------------------------------------
    # 4. Collect features for all application services
    # -------------------------------------------------

    def collect_features(self, window_start=None, window_end=None):

        if window_start is None or window_end is None:
            window_start, window_end = self.get_time_window()

        logs = self.collector.fetch_logs(
            start_time=window_start.isoformat(),
            end_time=window_end.isoformat()
        )

        # Exclude Prometheus metrics scraping logs.

        application_logs = [
            log for log in logs
            if not log.get("is_metrics_scrape", False)
            and log.get("service") in APPLICATION_SERVICES
        ]

        grouped_logs = self.collector.group_by_service(
            application_logs
        )

        records = []

        for service in APPLICATION_SERVICES:

            service_logs = grouped_logs.get(service, [])

            features = self.calculate_service_features(
                service,
                service_logs
            )

            features["window_start"] = window_start.isoformat()
            features["window_end"] = window_end.isoformat()
            features["window_seconds"] = self.window_seconds

            records.append(features)

        return records

    # -------------------------------------------------
    # 5. Display generated features
    # -------------------------------------------------

    @staticmethod
    def print_features(records):

        print("\n" + "=" * 85)
        print("ELASTICSEARCH LOG FEATURE AGGREGATION")
        print("=" * 85)

        for record in records:

            print(f"\nService: {record['service']}")

            for key, value in record.items():

                if key in ("service", "window_start", "window_end"):
                    continue

                print(f"  {key:<28}: {value}")

        print("\n" + "=" * 85)
        print(f"Generated {len(records)} service feature records.")
        print("=" * 85)

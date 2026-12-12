from datetime import datetime, timedelta, timezone
import math

from app.collectors.prometheus_collector import PrometheusCollector


APPLICATION_SERVICES = [
    "api-gateway",
    "user-service",
    "product-service",
    "order-service",
    "payment-service",
    "notification-service",
]


class PrometheusFeatureAggregator:
    """
    Converts Prometheus metrics into service-level feature records.

    Features are emitted every 30 seconds. Counter rates and latency
    calculations use a rolling 60-second Prometheus range for stability.
    """

    def __init__(
        self,
        collector=None,
        window_seconds=30,
        rate_range="5m",
    ):
        self.collector = collector or PrometheusCollector()
        self.window_seconds = window_seconds
        self.rate_range = rate_range

    @staticmethod
    def _value_to_float(value):
        try:
            number = float(value)

            if not math.isfinite(number):
                return None

            return number

        except (TypeError, ValueError):
            return None

    def _query_service_metric(self, promql, label_name="service", query_time=None):
        """Return a dictionary mapping service names to metric values."""
        results = self.collector.query(
            promql,
            time=query_time
        )
        values = {}

        for item in results:
            labels = item.get("metric", {})
            service = labels.get(label_name)

            if not service:
                continue

            values[service] = self._value_to_float(
                item.get("value", [None, 0])[1]
            )

        return values

    def _build_prometheus_queries(self):
        rate_range = self.rate_range

        return {
            "request_rate": (
                f"sum by (service) "
                f"(rate(http_requests_total[{rate_range}]))"
            ),
            "error_rate": (
                f"sum by (service) "
                f"(rate(http_requests_errors_total[{rate_range}]))"
            ),
            "average_latency": (
                f"("
                f"sum by (service) "
                f"(rate(http_request_duration_seconds_sum[{rate_range}]))"
                f") / "
                f"("
                f"sum by (service) "
                f"(rate(http_request_duration_seconds_count[{rate_range}]))"
                f")"
            ),
            "p50_latency": (
                f"histogram_quantile(0.50, "
                f"sum by (service, le) "
                f"(rate(http_request_duration_seconds_bucket[{rate_range}])))"
            ),
            "p95_latency": (
                f"histogram_quantile(0.95, "
                f"sum by (service, le) "
                f"(rate(http_request_duration_seconds_bucket[{rate_range}])))"
            ),
            "cpu_cores": (
                f"sum by (container_label_com_docker_compose_service) "
                f"(rate(container_cpu_usage_seconds_total"
                f'{{container_label_com_docker_compose_project="aegisops",'
                f'container_label_com_docker_compose_service=~'
                f'"{"|".join(APPLICATION_SERVICES)}"}}'
                f"[{rate_range}]))"
            ),
            "memory_bytes": (
                f"sum by (container_label_com_docker_compose_service) "
                f"(container_memory_working_set_bytes"
                f'{{container_label_com_docker_compose_project="aegisops",'
                f'container_label_com_docker_compose_service=~'
                f'"{"|".join(APPLICATION_SERVICES)}"}})'
            ),
        }

    def collect_features(self, window_start=None, window_end=None):
        """
        Collect current metrics and build one feature record per service.

        Request/error counts are estimated by multiplying their per-second
        rates by the configured 30-second feature interval.
        """
        now = datetime.now(timezone.utc)

        if window_start is None or window_end is None:
            epoch = int(now.timestamp())

            aligned_epoch = (
                epoch // self.window_seconds
            ) * self.window_seconds

            window_end = datetime.fromtimestamp(
                aligned_epoch,
                tz=timezone.utc
            )

            window_start = window_end - timedelta(
                seconds=self.window_seconds
            )

        queries = self._build_prometheus_queries()
        results = {}

        for feature_name, promql in queries.items():
            label_name = (
                "container_label_com_docker_compose_service"
                if feature_name in ("cpu_cores", "memory_bytes")
                else "service"
            )

            results[feature_name] = self._query_service_metric(
                promql,
                label_name=label_name,
                query_time=window_end.timestamp()
            )

        records = []

        for service in APPLICATION_SERVICES:
            request_rate = results["request_rate"].get(service, 0.0)
            error_rate = results["error_rate"].get(service, 0.0)

            request_rate = results["request_rate"].get(service) or 0.0
            error_rate = results["error_rate"].get(service) or 0.0

            request_count = request_rate * self.window_seconds
            error_count = error_rate * self.window_seconds

            avg_latency = results["average_latency"].get(service)
            p50_latency = results["p50_latency"].get(service)
            p95_latency = results["p95_latency"].get(service)

            cpu_cores = results["cpu_cores"].get(service) or 0.0
            memory_bytes = results["memory_bytes"].get(service) or 0.0

            record = {
                "window_start": window_start.isoformat(),
                "window_end": window_end.isoformat(),
                "collected_at": now.isoformat(),
                "service": service,
                "features": {
                    "request_count_estimated": round(request_count, 3),
                    "request_rate": round(request_rate, 6),
                    "error_count_estimated": round(error_count, 3),
                    "error_rate": round(error_rate, 6),
                    "avg_latency_ms": (
                        round(avg_latency * 1000, 3)
                        if avg_latency is not None else None
                    ),
                    "p50_latency_ms": (
                        round(p50_latency * 1000, 3)
                        if p50_latency is not None else None
                    ),
                    "p95_latency_ms": (
                        round(p95_latency * 1000, 3)
                        if p95_latency is not None else None
                    ),
                    "cpu_cores": round(cpu_cores, 6),
                    "memory_usage_bytes": round(memory_bytes, 2),
                },
                "metadata": {
                    "feature_window_seconds": self.window_seconds,
                    "rate_calculation_range": self.rate_range,
                    "count_type": "estimated_from_rate",
                },
            }

            records.append(record)

        return records

    def print_features(self):
        """Print a readable summary of the collected feature records."""
        records = self.collect_features()

        print("\n" + "=" * 85)
        print("PROMETHEUS FEATURE AGGREGATION")
        print("=" * 85)

        for record in records:
            print(f"\nService: {record['service']}")

            for name, value in record["features"].items():
                print(f"  {name:28s}: {value}")

        print("\n" + "=" * 85)
        print(f"Generated {len(records)} service feature records.")
        print("=" * 85)

        return records

from datetime import datetime, timedelta, timezone

from app.processing.prometheus_feature_aggregator import (
    PrometheusFeatureAggregator,
)
from app.processing.elasticsearch_feature_aggregator import (
    ElasticsearchFeatureAggregator,
)
from app.storage.feature_store import FeatureStore


APPLICATION_SERVICES = [
    "api-gateway",
    "user-service",
    "product-service",
    "order-service",
    "payment-service",
    "notification-service",
]


class FeatureCoordinator:

    def __init__(
        self,
        prometheus_aggregator=None,
        elasticsearch_aggregator=None,
        feature_store=None,
        window_seconds=30,
        ingestion_delay_seconds=15,
    ):

        self.prometheus_aggregator = (
            prometheus_aggregator or PrometheusFeatureAggregator()
        )

        self.elasticsearch_aggregator = (
            elasticsearch_aggregator or ElasticsearchFeatureAggregator()
        )

        self.feature_store = feature_store or FeatureStore()

        self.window_seconds = window_seconds
        self.ingestion_delay_seconds = ingestion_delay_seconds

    # --------------------------------------------------
    # 1. Determine common time window
    # --------------------------------------------------

    def get_time_window(self):

        now = datetime.now(timezone.utc)

        adjusted_timestamp = (
            now.timestamp() - self.ingestion_delay_seconds
        )

        aligned_timestamp = (
            int(adjusted_timestamp) // self.window_seconds
        ) * self.window_seconds

        window_end = datetime.fromtimestamp(
            aligned_timestamp,
            tz=timezone.utc,
        )

        window_start = window_end - timedelta(
            seconds=self.window_seconds
        )

        return window_start, window_end

    # --------------------------------------------------
    # 2. Combine features from both sources
    # --------------------------------------------------

    def combine_features(
        self,
        prometheus_records,
        elasticsearch_records,
        window_start,
        window_end,
    ):

        prometheus_by_service = {
            record["service"]: record
            for record in prometheus_records
        }

        elasticsearch_by_service = {
            record["service"]: record
            for record in elasticsearch_records
        }

        combined_records = []

        for service in APPLICATION_SERVICES:

            prometheus_record = prometheus_by_service.get(
                service, {}
            )

            elasticsearch_record = elasticsearch_by_service.get(
                service, {}
            )

            prometheus_features = prometheus_record.get(
                "features", {}
            )

            elasticsearch_features = elasticsearch_record

            # Elasticsearch-derived features

            log_features = {
                "total_log_count": elasticsearch_features.get(
                    "total_log_count", 0
                ),
                "error_count": elasticsearch_features.get(
                    "error_count", 0
                ),
                "warning_count": elasticsearch_features.get(
                    "warning_count", 0
                ),
                "info_count": elasticsearch_features.get(
                    "info_count", 0
                ),
                "debug_count": elasticsearch_features.get(
                    "debug_count", 0
                ),
                "trace_count": elasticsearch_features.get(
                    "trace_count", 0
                ),
                "unknown_count": elasticsearch_features.get(
                    "unknown_count", 0
                ),
                "log_error_rate": elasticsearch_features.get(
                    "error_rate", 0.0
                ),
                "http_request_count": elasticsearch_features.get(
                    "http_request_count", 0
                ),
                "http_error_count": elasticsearch_features.get(
                    "http_error_count", 0
                ),
                "http_error_rate_logs": elasticsearch_features.get(
                    "http_error_rate", 0.0
                ),
                "avg_response_time_ms": elasticsearch_features.get(
                    "avg_response_time_ms"
                ),
                "p95_response_time_ms": elasticsearch_features.get(
                    "p95_response_time_ms"
                ),
                "status_class_counts": elasticsearch_features.get(
                    "status_class_counts", {}
                ),
                "log_level_counts": elasticsearch_features.get(
                    "log_level_counts", {}
                ),
            }

            # Prometheus-derived features

            metric_features = {
                "request_count_estimated": prometheus_features.get(
                    "request_count_estimated"
                ),
                "request_rate": prometheus_features.get(
                    "request_rate"
                ),
                "error_count_estimated": prometheus_features.get(
                    "error_count_estimated"
                ),
                "prometheus_error_rate": prometheus_features.get(
                    "error_rate"
                ),
                "avg_latency_ms": prometheus_features.get(
                    "avg_latency_ms"
                ),
                "p50_latency_ms": prometheus_features.get(
                    "p50_latency_ms"
                ),
                "p95_latency_ms": prometheus_features.get(
                    "p95_latency_ms"
                ),
                "cpu_cores": prometheus_features.get(
                    "cpu_cores"
                ),
                "memory_usage_bytes": prometheus_features.get(
                    "memory_usage_bytes"
                ),
            }

            combined_record = {
                "service": service,

                "window_start": window_start.isoformat(),
                "window_end": window_end.isoformat(),

                "features": {
                    **log_features,
                    **metric_features,
                },

                "metadata": {
                    "feature_window_seconds": self.window_seconds,

                    "ingestion_delay_seconds": (
                        self.ingestion_delay_seconds
                    ),

                    "sources": [
                        "elasticsearch",
                        "prometheus",
                    ],

                    "prometheus_rate_calculation_range": (
                        prometheus_record.get(
                            "metadata", {}
                        ).get("rate_calculation_range")
                    ),

                    "prometheus_count_type": (
                        prometheus_record.get(
                            "metadata", {}
                        ).get("count_type")
                    ),
                },
            }

            combined_records.append(combined_record)

        return combined_records

    # --------------------------------------------------
    # 3. Collect, combine and store features
    # --------------------------------------------------

    def collect_features(self):

        window_start, window_end = self.get_time_window()

        print("\n" + "=" * 85)
        print("FEATURE COLLECTION")
        print("=" * 85)

        print(f"Window Start: {window_start.isoformat()}")
        print(f"Window End:   {window_end.isoformat()}")

        # Collect Prometheus features

        print("\nCollecting Prometheus features...")

        prometheus_records = (
            self.prometheus_aggregator.collect_features(
                window_start=window_start,
                window_end=window_end,
            )
        )

        # Collect Elasticsearch features

        print("Collecting Elasticsearch features...")

        elasticsearch_records = (
            self.elasticsearch_aggregator.collect_features(
                window_start=window_start,
                window_end=window_end,
            )
        )

        # Combine both sources

        print("Combining features...")

        combined_records = self.combine_features(
            prometheus_records=prometheus_records,
            elasticsearch_records=elasticsearch_records,
            window_start=window_start,
            window_end=window_end,
        )

        # Persist combined records

        print("Saving features to Feature Store...")

        storage_result = self.feature_store.save_records(
            combined_records
        )

        print("\nFeature Storage Summary")
        print("-" * 40)

        print(
            f"New records saved: "
            f"{storage_result['saved']}"
        )

        print(
            f"Duplicates skipped: "
            f"{storage_result['skipped']}"
        )

        print(
            f"Total stored records: "
            f"{self.feature_store.get_record_count()}"
        )

        print("\nFeature collection completed successfully.")

        return combined_records

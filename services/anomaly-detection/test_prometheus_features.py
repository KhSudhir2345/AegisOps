import json

from app.processing.prometheus_feature_aggregator import (
    PrometheusFeatureAggregator,
)


def main():
    aggregator = PrometheusFeatureAggregator()

    records = aggregator.collect_features()

    aggregator.print_features()

    # Save the records so we can inspect and reuse them later.
    output_file = "services/anomaly-detection/prometheus_features.json"

    with open(output_file, "w") as file:
        json.dump(records, file, indent=4)

    print(f"\nFeature records saved to: {output_file}")


if __name__ == "__main__":
    main()

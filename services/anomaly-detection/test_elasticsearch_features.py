import json

from app.processing.elasticsearch_feature_aggregator import (
    ElasticsearchFeatureAggregator
)


def main():

    aggregator = ElasticsearchFeatureAggregator(
        window_seconds=30
    )

    records = aggregator.collect_features()

    aggregator.print_features(records)

    output_file = (
        "services/anomaly-detection/elasticsearch_features.json"
    )

    with open(output_file, "w") as file:
        json.dump(records, file, indent=4)

    print(f"\nFeature records saved to: {output_file}")


if __name__ == "__main__":
    main()

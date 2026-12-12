import json

from app.detectors.statistical_detector import (
    StatisticalAnomalyDetector,
)
from app.storage.feature_store import FeatureStore


def main():

    feature_store = FeatureStore()

    detector = StatisticalAnomalyDetector(
        feature_store=feature_store,
        history_minutes=30,
        min_history=5,
        warning_threshold=2.0,
        anomaly_threshold=3.0,
    )

    results = detector.detect()

    print("\n" + "=" * 85)
    print("STATISTICAL ANOMALY DETECTION")
    print("=" * 85)

    print(
        f"\nServices analyzed: {results['analyzed_services']}"
    )

    print(
        f"Anomalies detected: {results['anomaly_count']}"
    )

    for service_result in results["service_results"]:

        print("\n" + "-" * 65)

        print(f"Service: {service_result['service']}")
        print(f"Severity: {service_result['severity']}")

        for feature, details in service_result["features"].items():

            print(f"\n  Feature: {feature}")
            print(f"  Status: {details['status']}")

            if "z_score" in details:
                print(f"  Z-score: {details['z_score']}")

            if "historical_mean" in details:
                print(
                    f"  Historical mean: "
                    f"{details['historical_mean']}"
                )

    print("\n" + "=" * 85)

    output_file = (
        "services/anomaly-detection/statistical_results.json"
    )

    with open(output_file, "w") as file:
        json.dump(results, file, indent=4)

    print(f"Results saved to: {output_file}")

    print("=" * 85)


if __name__ == "__main__":
    main()

import json

from app.processing.feature_coordinator import FeatureCoordinator


def main():

    coordinator = FeatureCoordinator()

    records = coordinator.collect_features()

    print("\n" + "=" * 90)
    print("COMBINED FEATURE RECORDS")
    print("=" * 90)

    for record in records:

        print(f"\nService: {record['service']}")
        print(f"Window: {record['window_start']} -> {record['window_end']}")

        for name, value in record["features"].items():
            print(f"  {name:<30}: {value}")

    output_file = (
        "services/anomaly-detection/combined_features.json"
    )

    with open(output_file, "w") as file:
        json.dump(records, file, indent=4)

    print("\n" + "=" * 90)
    print(f"Generated {len(records)} combined feature records.")
    print(f"Saved to: {output_file}")
    print("=" * 90)


if __name__ == "__main__":
    main()

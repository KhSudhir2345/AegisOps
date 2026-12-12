import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


class FeatureStore:

    def __init__(self, file_path=None):

        self.file_path = Path(
            file_path or
            "services/anomaly-detection/data/feature_history.jsonl"
        )

        self.file_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        self.file_path.touch(exist_ok=True)

    def _get_existing_keys(self):
        """
        Read existing service/window combinations to prevent duplicates.
        """

        existing_keys = set()

        with self.file_path.open("r") as file:

            for line in file:

                if not line.strip():
                    continue

                try:
                    record = json.loads(line)

                    key = (
                        record.get("service"),
                        record.get("window_start"),
                        record.get("window_end"),
                    )

                    existing_keys.add(key)

                except json.JSONDecodeError:
                    continue

        return existing_keys

    def save_records(self, records):
        """
        Append new records while avoiding duplicate service/window entries.
        """

        existing_keys = self._get_existing_keys()

        saved_count = 0
        skipped_count = 0

        with self.file_path.open("a") as file:

            for record in records:

                key = (
                    record.get("service"),
                    record.get("window_start"),
                    record.get("window_end"),
                )

                if key in existing_keys:
                    skipped_count += 1
                    continue

                file.write(
                    json.dumps(record, allow_nan=False) + "\n"
                )

                existing_keys.add(key)
                saved_count += 1

        return {
            "saved": saved_count,
            "skipped": skipped_count,
        }

    def get_recent_features(self, minutes=10):
        """
        Return records whose windows ended within the last N minutes.
        """

        cutoff = datetime.now(timezone.utc) - timedelta(
            minutes=minutes
        )

        recent_records = []

        with self.file_path.open("r") as file:

            for line in file:

                if not line.strip():
                    continue

                try:
                    record = json.loads(line)

                    window_end = datetime.fromisoformat(
                        record["window_end"]
                    )

                    if window_end >= cutoff:
                        recent_records.append(record)

                except (json.JSONDecodeError, KeyError, ValueError):
                    continue

        return recent_records

    def get_record_count(self):
        """Return the total number of valid stored records."""

        count = 0

        with self.file_path.open("r") as file:

            for line in file:

                if not line.strip():
                    continue

                try:
                    json.loads(line)
                    count += 1
                except json.JSONDecodeError:
                    continue

        return count

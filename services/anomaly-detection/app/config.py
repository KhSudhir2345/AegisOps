import os
from pathlib import Path

import yaml


SERVICE_ROOT = Path(__file__).resolve().parents[1]


def _load_yaml(path):
    try:
        with open(path) as handle:
            return yaml.safe_load(handle) or {}
    except FileNotFoundError:
        return {}


class Settings:

    ELASTICSEARCH_URL = os.getenv(
        "ELASTICSEARCH_URL",
        "http://elasticsearch:9200"
    )

    PROMETHEUS_URL = os.getenv(
        "PROMETHEUS_URL",
        "http://prometheus:9090"
    )

    # Index pattern for application logs written by Logstash.
    LOG_INDEX = os.getenv(
        "LOG_INDEX",
        "aiops-logs-v2-*"
    )

    ANOMALY_INDEX = os.getenv("ANOMALY_INDEX", "aiops-anomalies")
    INCIDENT_INDEX = os.getenv("INCIDENT_INDEX", "aiops-incidents")

    # Which deployment's logs to analyse: "compose" or "k8s".
    PLATFORM = os.getenv("DEPLOY_ENV", "compose")

    CONFIG_FILE = os.getenv(
        "AIOPS_CONFIG",
        str(SERVICE_ROOT / "config" / "aiops.yaml")
    )

    DATA_DIR = Path(os.getenv("DATA_DIR", str(SERVICE_ROOT / "data")))

    API_HOST = os.getenv("API_HOST", "0.0.0.0")
    API_PORT = int(os.getenv("API_PORT", 8000))

    # Prometheus label that identifies a pod/instance (k8s relabelled "pod",
    # compose uses "instance").
    PROM_POD_LABEL = os.getenv("PROM_POD_LABEL", "instance")

    def __init__(self):
        self.config = _load_yaml(self.CONFIG_FILE)

        detection = self.config.setdefault("detection", {})
        self.WINDOW_SIZE = int(os.getenv("WINDOW_SIZE", detection.get("window_seconds", 15)))
        self.INGESTION_DELAY = int(os.getenv("INGESTION_DELAY", detection.get("ingestion_delay_seconds", 8)))
        detection["window_seconds"] = self.WINDOW_SIZE
        detection["ingestion_delay_seconds"] = self.INGESTION_DELAY

        self.HISTORY_DURATION = int(os.getenv(
            "HISTORY_DURATION",
            self.WINDOW_SIZE * detection.get("history_windows", 80)
        ))

        self.SERVICES = self.config.get("services", [
            "api-gateway", "user-service", "product-service",
            "order-service", "payment-service", "notification-service",
        ])

    @property
    def detection(self):
        return self.config.get("detection", {})

    @property
    def rca(self):
        return self.config.get("rca", {})

    @property
    def dependencies(self):
        return self.config.get("dependencies", {})


settings = Settings()

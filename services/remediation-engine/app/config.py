import os
from pathlib import Path

import yaml

SERVICE_ROOT = Path(__file__).resolve().parents[1]


def _bool(name, default):
    value = os.getenv(name)
    if value is None:
        return default
    return value.lower() in ("1", "true", "yes", "on")


class Settings:
    def __init__(self):
        self.POLICY_FILE = os.getenv("POLICY_FILE", str(SERVICE_ROOT / "config" / "policy.yaml"))
        with open(self.POLICY_FILE) as handle:
            self.policy = yaml.safe_load(handle) or {}
        s = self.policy.setdefault("settings", {})
        if os.getenv("COOLDOWN_SECONDS"):
            s["cooldown_seconds"] = int(os.environ["COOLDOWN_SECONDS"])

        self.AIOPS_ENGINE_URL = os.getenv("AIOPS_ENGINE_URL", "http://aiops-engine:8000").rstrip("/")
        self.PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus:9090").rstrip("/")
        self.ELASTICSEARCH_URL = os.getenv("ELASTICSEARCH_URL", "").rstrip("/")
        self.AUDIT_INDEX = os.getenv("AUDIT_INDEX", "aiops-remediation-audit")
        self.NAMESPACE = os.getenv("TARGET_NAMESPACE", "aegisops")
        self.PLATFORM = os.getenv("DEPLOY_ENV", "k8s")
        self.DATA_DIR = Path(os.getenv("DATA_DIR", str(SERVICE_ROOT / "data")))
        self.POLL_SECONDS = float(os.getenv("POLL_SECONDS", 5))
        self.API_PORT = int(os.getenv("API_PORT", 8001))

        # Safety switches (also changeable at runtime through POST /control).
        self.AUTO_REMEDIATION_ENABLED = _bool("AUTO_REMEDIATION_ENABLED", True)   # kill switch
        self.DRY_RUN = _bool("DRY_RUN", False)

        # Escalation channels.
        self.NOTIFICATION_URL = os.getenv("NOTIFICATION_URL", "")   # notification-service base URL
        self.OPS_USER_ID = int(os.getenv("OPS_USER_ID", 1))
        self.ESCALATION_WEBHOOK_URL = os.getenv("ESCALATION_WEBHOOK_URL", "")

    @property
    def rules(self):
        return self.policy.get("rules", [])

    @property
    def options(self):
        return self.policy.get("settings", {})


settings = Settings()

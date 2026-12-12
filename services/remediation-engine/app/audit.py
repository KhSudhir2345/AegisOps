"""Audit log: every decision and action, JSONL + Elasticsearch (Kibana)."""

import json
import logging
import threading
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import requests

log = logging.getLogger(__name__)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


class AuditLog:

    def __init__(self, path, es_url="", index="aiops-remediation-audit"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)
        self.es_url = es_url
        self.index = index
        self.lock = threading.Lock()

    def record(self, incident_id, decision, actor="remediation-engine", rule=None, action=None,
               parameters=None, outcome=None, details=None, dry_run=False):
        entry = {
            "audit_id": f"AUD-{uuid.uuid4().hex[:10]}",
            "@timestamp": now_iso(),
            "incident_id": incident_id,
            "decision": decision,
            "rule": rule,
            "action": action,
            "parameters": parameters or {},
            "actor": actor,
            "dry_run": dry_run,
            "outcome": outcome,
            "details": details or {},
        }
        with self.lock, self.path.open("a") as handle:
            handle.write(json.dumps(entry, default=str) + "\n")
        log.info("AUDIT %s %s %s %s -> %s", incident_id, decision, action or "", rule or "", outcome or "")
        if self.es_url:
            try:
                requests.put(f"{self.es_url}/{self.index}/_doc/{entry['audit_id']}",
                             data=json.dumps(entry, default=str),
                             headers={"Content-Type": "application/json"}, timeout=5).raise_for_status()
            except requests.RequestException as error:
                log.warning("audit not indexed in Elasticsearch: %s", error)
        return entry

    def tail(self, limit=200):
        with self.lock, self.path.open() as handle:
            lines = deque(handle, maxlen=limit)
        return [json.loads(line) for line in lines if line.strip()]

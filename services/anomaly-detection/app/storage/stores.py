"""
Persistence for the AIOps engine.

  WindowStore    data/windows.jsonl     one feature record per service/window,
                                        including the detection outcome
                                        (the labelled dataset for evaluation)
  AnomalyStore   data/anomalies.jsonl   anomaly events (+ ES index aiops-anomalies)
  IncidentStore  data/incidents.json    incident records (+ ES index aiops-incidents)
"""

import json
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path


def now_iso():
    return datetime.now(timezone.utc).isoformat()


class JsonlStore:

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)
        self.lock = threading.Lock()

    def append(self, records):
        with self.lock, self.path.open("a") as handle:
            for record in records:
                handle.write(json.dumps(record, default=str) + "\n")

    def tail(self, limit=1000):
        with self.lock, self.path.open() as handle:
            lines = deque(handle, maxlen=limit)
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def read_all(self):
        return self.tail(limit=10 ** 9)


class WindowStore(JsonlStore):

    def recent_by_service(self, services, per_service):
        records = self.tail(limit=per_service * max(len(services), 1) * 2)
        return [r for r in records if r.get("service") in services]


class AnomalyStore(JsonlStore):

    def __init__(self, path, es_writer=None, index="aiops-anomalies"):
        super().__init__(path)
        self.es = es_writer
        self.index = index

    def publish(self, events):
        if not events:
            return
        self.append(events)
        if self.es:
            for event in events:
                doc = dict(event)
                doc["@timestamp"] = event["window_end"]
                self.es.index(self.index, doc, doc_id=event["anomaly_id"])


class IncidentStore:

    def __init__(self, path, es_writer=None, index="aiops-incidents"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.es = es_writer
        self.index = index
        self.lock = threading.RLock()
        self.incidents = {}
        self.counter = 0
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text())
                self.incidents = data.get("incidents", {})
                self.counter = data.get("counter", len(self.incidents))
            except ValueError:
                pass

    def next_id(self):
        with self.lock:
            self.counter += 1
            return f"INC-{self.counter:04d}"

    def save(self, incident):
        with self.lock:
            incident["updated_at"] = now_iso()
            self.incidents[incident["incident_id"]] = incident
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"counter": self.counter, "incidents": self.incidents}, default=str))
            tmp.replace(self.path)
        if self.es:
            doc = dict(incident)
            doc["@timestamp"] = incident.get("created_at")
            self.es.index(self.index, doc, doc_id=incident["incident_id"])

    def get(self, incident_id):
        with self.lock:
            incident = self.incidents.get(incident_id)
            return json.loads(json.dumps(incident, default=str)) if incident else None

    def list(self, statuses=None):
        with self.lock:
            items = [json.loads(json.dumps(i, default=str)) for i in self.incidents.values()]
        if statuses:
            items = [i for i in items if i.get("status") in statuses]
        return sorted(items, key=lambda i: i.get("created_at", ""), reverse=True)

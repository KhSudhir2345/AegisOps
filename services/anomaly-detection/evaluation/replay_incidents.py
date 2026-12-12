#!/usr/bin/env python3
"""
Offline replay of a recorded run through the CURRENT detection, incident
grouping and RCA code (evidence is re-read from Elasticsearch, which still
holds the run's logs). Writes incidents_replay.json next to the run, so the
RCA scorer can be pointed at it:

  venv/bin/python evaluation/replay_incidents.py evaluation/runs/phase3-main
  venv/bin/python evaluation/evaluate_rca.py evaluation/runs/phase3-main --incidents incidents_replay.json
"""

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("ELASTICSEARCH_URL", "http://localhost:9200")

from app.collectors.elasticsearch_collector import ElasticsearchCollector  # noqa: E402
from app.config import settings  # noqa: E402
from app.detectors.engine import DetectionEngine  # noqa: E402
from app.rca.analyzer import RCAAnalyzer  # noqa: E402
from app.rca.dependency_graph import DependencyGraph  # noqa: E402
from app.rca.incident_manager import IncidentManager  # noqa: E402
from app.storage.stores import IncidentStore  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run")
    args = parser.parse_args()
    run = Path(args.run)
    windows = [json.loads(l) for l in next(run.glob("windows_*.jsonl")).read_text().splitlines() if l.strip()]
    by_window = defaultdict(list)
    for w in windows:
        by_window[w["window_start"]].append(w)

    out = run / "incidents_replay.json"
    out.unlink(missing_ok=True)
    graph = DependencyGraph(settings.dependencies, settings.SERVICES)
    detector = DetectionEngine(settings.detection)
    analyzer = RCAAnalyzer(ElasticsearchCollector(), graph, settings.rca, settings.detection.get("thresholds"))
    manager = IncidentManager(IncidentStore(out), analyzer, graph, settings.rca, settings.WINDOW_SIZE)
    delay = timedelta(seconds=settings.INGESTION_DELAY)

    clock = {"now": None}
    manager.clock = lambda: clock["now"]
    for start in sorted(by_window):
        records = by_window[start]
        _, events = detector.process(records)
        clock["now"] = datetime.fromisoformat(records[0]["window_end"].replace("Z", "+00:00")).astimezone(timezone.utc) + delay
        manager.process(events, now=clock["now"])
    incidents = manager.store.list()
    print(f"{len(incidents)} incidents replayed -> {out}")


if __name__ == "__main__":
    main()

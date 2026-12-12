#!/usr/bin/env python3
"""
Phase 3 live evaluation run (labelled dataset).

Runs the AIOps engine in-process against the live Docker Compose stack while
steady traffic flows through the gateway, then repeatedly injects known
faults (interleaved, each scenario N times) and records ground-truth labels.

  venv/bin/python evaluation/run_detection_eval.py --reps 5

Output: evaluation/runs/<run-id>/{windows,anomalies}_compose.jsonl, labels.json
Score it with evaluation/evaluate_detection.py <run-dir>.
"""

import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
RUN_ID = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

parser = argparse.ArgumentParser()
parser.add_argument("--reps", type=int, default=5)
parser.add_argument("--warmup", type=int, default=510, help="seconds of healthy traffic first")
parser.add_argument("--fault-seconds", type=int, default=75)
parser.add_argument("--recovery-seconds", type=int, default=105)
parser.add_argument("--rps", type=float, default=5.0)
parser.add_argument("--run-dir", default=str(HERE / "runs" / RUN_ID))
args = parser.parse_args()

run_dir = Path(args.run_dir)
run_dir.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("ELASTICSEARCH_URL", "http://localhost:9200")
os.environ.setdefault("PROMETHEUS_URL", "http://localhost:9090")
os.environ["DATA_DIR"] = str(run_dir)
os.environ["ANOMALY_INDEX"] = "aiops-anomalies-eval"
os.environ["INCIDENT_INDEX"] = "aiops-incidents-eval"

sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "fault-injection"))

import logging  # noqa: E402

from app.main import AIOpsEngine  # noqa: E402
from fault import compose_call  # noqa: E402
from traffic_generator import TrafficGenerator  # noqa: E402
from stall_monitor import StallMonitor  # noqa: E402

SCENARIOS = [
    {"name": "payment_http_500", "service": "payment-service", "fault": {"error_rate": 0.5}},
    {"name": "payment_latency", "service": "payment-service", "fault": {"latency_ms": 1500}},
    {"name": "product_db_failure", "service": "product-service", "fault": {"db_failure": True}},
]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                    handlers=[logging.FileHandler(run_dir / "engine.log"), logging.StreamHandler()])
log = logging.getLogger("eval")


def now():
    return datetime.now(timezone.utc).isoformat()


def main():
    StallMonitor(run_dir / "stalls.json").start()
    for svc in ("payment-service", "product-service"):
        compose_call(svc, "DELETE")

    engine = AIOpsEngine(data_dir=run_dir)
    threading.Thread(target=engine.run_forever, daemon=True).start()

    traffic = TrafficGenerator(rps=args.rps, seed=42)
    traffic.seed_data()
    traffic.start_background()

    meta = {"run_id": run_dir.name, "started_at": now(), "args": vars(args), "scenarios": SCENARIOS,
            "window_seconds": engine.pipeline.window_seconds,
            "ingestion_delay_seconds": engine.pipeline.delay_seconds, "labels": []}

    def save():
        (run_dir / "labels.json").write_text(json.dumps(meta, indent=2))

    log.info("warm-up: %ss of healthy traffic", args.warmup)
    time.sleep(args.warmup)
    meta["evaluation_started_at"] = now()
    save()

    try:
        for rep in range(1, args.reps + 1):
            for scenario in SCENARIOS:
                label = {"scenario": scenario["name"], "rep": rep, "service": scenario["service"],
                         "fault": scenario["fault"], "start": now()}
                compose_call(scenario["service"], "PUT", scenario["fault"])
                log.info("INJECT %s rep %d", scenario["name"], rep)
                time.sleep(args.fault_seconds)
                compose_call(scenario["service"], "DELETE")
                label["end"] = now()
                meta["labels"].append(label)
                save()
                log.info("CLEAR  %s rep %d", scenario["name"], rep)
                time.sleep(args.recovery_seconds)
    finally:
        for svc in ("payment-service", "product-service"):
            compose_call(svc, "DELETE")
        meta["finished_at"] = now()
        meta["traffic"] = traffic.stats
        save()
        traffic.stop()
        engine.stop_event.set()
        log.info("run complete: %s", run_dir)


if __name__ == "__main__":
    main()

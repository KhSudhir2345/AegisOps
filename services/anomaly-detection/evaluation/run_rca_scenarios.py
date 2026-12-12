#!/usr/bin/env python3
"""
Phase 4 RCA scenario runner (Docker Compose stack).

Runs the AIOps engine in-process with steady traffic, injects each scenario
from a healthy state, waits for the resulting incident(s) to close and
records them with the expected outcome. Score with evaluate_rca.py.

  venv/bin/python evaluation/run_rca_scenarios.py --reps 2
  venv/bin/python evaluation/run_rca_scenarios.py --only notification_only
"""

import argparse
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]

SCENARIOS = {
    # plan #2: payment latency above the order->payment timeout (5 s)
    "payment_latency_timeouts": {"faults": {"payment-service": {"latency_ms": 6000}},
                                 "expect": {"source": "payment-service"}},
    # plan #3: notification-only failure must not blame payment
    "notification_only": {"faults": {"notification-service": {"error_rate": 0.9}},
                          "expect": {"source": "notification-service", "not_blamed": ["payment-service"]}},
    # plan #5: unrelated anomalies in two services -> separate incidents (or uncertain)
    "unrelated_two_services": {"faults": {"user-service": {"error_rate": 0.9},
                                          "notification-service": {"latency_ms": 2500}},
                               "expect": {"separate_incidents": ["user-service", "notification-service"]}},
    # novel pattern with two independent origins -> must be reported uncertain
    "conflicting_origins": {"faults": {"order-service": {"error_rate": 0.4},
                                       "payment-service": {"error_rate": 0.6}},
                            "expect": {"uncertain": True}},
    # plan #1 and #4 are also covered here for completeness
    "payment_http_500": {"faults": {"payment-service": {"error_rate": 0.6}},
                         "expect": {"source": "payment-service"}},
    "product_db_failure": {"faults": {"product-service": {"db_failure": True}},
                           "expect": {"source": "product-service"}},
}

parser = argparse.ArgumentParser()
parser.add_argument("--reps", type=int, default=1)
parser.add_argument("--only", nargs="*")
parser.add_argument("--warmup", type=int, default=240)
parser.add_argument("--fault-seconds", type=int, default=75)
parser.add_argument("--settle-seconds", type=int, default=150)
parser.add_argument("--rps", type=float, default=5.0)
parser.add_argument("--max-attempts", type=int, default=3,
                    help="repeat an experiment hit by a host (VM) freeze up to N times")
parser.add_argument("--run-dir", default=str(HERE / "runs" / ("rca-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))))
args = parser.parse_args()

run_dir = Path(args.run_dir)
run_dir.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("ELASTICSEARCH_URL", "http://localhost:9200")
os.environ.setdefault("PROMETHEUS_URL", "http://localhost:9090")
os.environ["DATA_DIR"] = str(run_dir)
os.environ["ANOMALY_INDEX"] = "aiops-anomalies-eval"
os.environ["INCIDENT_INDEX"] = "aiops-incidents-eval"
sys.path[:0] = [str(HERE.parent), str(ROOT / "scripts"), str(ROOT / "scripts" / "fault-injection")]

from app.main import AIOpsEngine  # noqa: E402
from fault import PORTS, compose_call  # noqa: E402
from traffic_generator import TrafficGenerator  # noqa: E402
from stall_monitor import StallMonitor  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                    handlers=[logging.FileHandler(run_dir / "engine.log"), logging.StreamHandler()])
log = logging.getLogger("rca-eval")


def now():
    return datetime.now(timezone.utc).isoformat()


def clear_all():
    for svc in PORTS:
        compose_call(svc, "DELETE")


def main():
    stalls = StallMonitor(run_dir / "stalls.json").start()
    clear_all()
    engine = AIOpsEngine(data_dir=run_dir)
    threading.Thread(target=engine.run_forever, daemon=True).start()
    traffic = TrafficGenerator(rps=args.rps, seed=7)
    traffic.seed_data()
    traffic.start_background()

    names = args.only or list(SCENARIOS)
    meta = {"run_id": run_dir.name, "started_at": now(), "labels": [],
            "window_seconds": engine.pipeline.window_seconds}

    def save():
        (run_dir / "labels.json").write_text(json.dumps(meta, indent=2))

    log.info("warm-up %ss", args.warmup)
    time.sleep(args.warmup)
    meta["evaluation_started_at"] = now()
    try:
        for rep in range(1, args.reps + 1):
            for name in names:
              scenario = SCENARIOS[name]
              for attempt in range(1, args.max_attempts + 1):
                  # start from a healthy state: no active incident
                  deadline = time.time() + 240
                  while engine.incidents.list(("open", "investigating")) and time.time() < deadline:
                      time.sleep(5)
                  label = {"scenario": name, "rep": rep, "faults": scenario["faults"],
                           "expect": scenario["expect"], "start": now()}
                  for svc, fault in scenario["faults"].items():
                      compose_call(svc, "PUT", fault)
                  log.info("INJECT %s rep %d", name, rep)
                  time.sleep(args.fault_seconds)
                  clear_all()
                  label["end"] = now()
                  log.info("CLEAR  %s rep %d", name, rep)
                  time.sleep(args.settle_seconds)
                  t0 = datetime.fromisoformat(label["start"]).timestamp() - 60
                  hit = [x for x in stalls.stalls
                         if datetime.fromisoformat(x["end"]).timestamp() > t0]
                  label["attempt"] = attempt
                  label["host_stalls"] = hit
                  meta["labels"].append(label)
                  save()
                  if not hit:
                      break
                  log.warning("host freeze during %s rep %d (%s): repeating", name, rep,
                              ", ".join(f"{x['seconds']}s" for x in hit))
    finally:
        clear_all()
        meta["finished_at"] = now()
        save()
        traffic.stop()
        engine.stop_event.set()


if __name__ == "__main__":
    main()

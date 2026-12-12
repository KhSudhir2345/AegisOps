"""
AegisOps AIOps engine: Phase 3 (anomaly detection) + Phase 4 (probable RCA).

Every window (default 15 s, after an ingestion delay) it:
  1. builds per-service features from Elasticsearch logs and Prometheus,
  2. runs the detector ensemble and emits anomaly events,
  3. groups anomalies into incidents and ranks probable root causes,
  4. serves everything through a REST API + dashboard (port 8000).

It never calls Kubernetes; remediation is a separate service.

Usage:
  python -m app.main            run continuously
  python -m app.main --once     process the latest window once and exit
"""

import argparse
import logging
import signal
import threading
import time
from datetime import datetime, timedelta, timezone

from app.api.server import ApiServer
from app.collectors.elasticsearch_collector import ElasticsearchCollector, ElasticsearchWriter
from app.config import settings
from app.detectors.engine import DetectionEngine
from app.processing.feature_pipeline import FeaturePipeline
from app.rca.analyzer import RCAAnalyzer
from app.rca.dependency_graph import DependencyGraph
from app.rca.incident_manager import IncidentManager
from app.stall_guard import StallGuard
from app.storage.stores import AnomalyStore, IncidentStore, WindowStore

log = logging.getLogger("aiops")


class AIOpsEngine:

    def __init__(self, data_dir=None, es_writer=True):
        data_dir = data_dir or settings.DATA_DIR
        data_dir.mkdir(parents=True, exist_ok=True)
        writer = ElasticsearchWriter() if es_writer else None

        self.es = ElasticsearchCollector()
        self.pipeline = FeaturePipeline(es_collector=self.es)
        self.detector = DetectionEngine(settings.detection)
        self.windows = WindowStore(data_dir / f"windows_{settings.PLATFORM}.jsonl")
        self.anomaly_store = AnomalyStore(data_dir / f"anomalies_{settings.PLATFORM}.jsonl",
                                          writer, settings.ANOMALY_INDEX)
        self.incidents = IncidentStore(data_dir / f"incidents_{settings.PLATFORM}.json",
                                       writer, settings.INCIDENT_INDEX)
        self.graph = DependencyGraph(settings.dependencies, settings.SERVICES)
        self.analyzer = RCAAnalyzer(self.es, self.graph, settings.rca, settings.detection.get("thresholds"))
        self.incident_manager = IncidentManager(self.incidents, self.analyzer, self.graph,
                                                settings.rca, settings.WINDOW_SIZE)

        self.latest_records = []
        self.last_window_end = None
        self.windows_processed = 0
        self.anomalies_emitted = 0
        self.last_error = None
        self.stop_event = threading.Event()
        guard_cfg = settings.detection.get("stall_guard", {})
        self.stall_guard = StallGuard(guard_cfg.get("threshold_seconds", 5),
                                      guard_cfg.get("grace_seconds", 20))
        if guard_cfg.get("enabled", True):
            self.stall_guard.start()
        self.windows_skipped_stall = 0

        self._warm_start()

    def _warm_start(self):
        history = self.windows.recent_by_service(settings.SERVICES, self.detector.history_windows)
        self.detector.load_history(history)
        if history:
            self.last_window_end = max(r["window_end"] for r in history)
            for r in history[-len(settings.SERVICES):]:
                self.pipeline.previous.setdefault(r["service"], []).append(r["features"])
        log.info("Warm start: %d stored windows loaded", len(history))

    def status(self):
        return {
            "platform": settings.PLATFORM,
            "window_seconds": settings.WINDOW_SIZE,
            "ingestion_delay_seconds": settings.INGESTION_DELAY,
            "last_window_end": self.last_window_end,
            "windows_processed": self.windows_processed,
            "anomalies_emitted": self.anomalies_emitted,
            "windows_skipped_host_stall": self.windows_skipped_stall,
            "active_incidents": len(self.incidents.list(("open", "investigating", "mitigating"))),
            "last_error": self.last_error,
        }

    # ------------------------------------------------------------------

    def process_window(self, window_start, window_end):
        records = self.pipeline.build(window_start, window_end)
        stalls = self.stall_guard.overlapping(window_start, window_end)
        if stalls:
            return self._record_stalled_window(window_start, window_end, records, stalls)
        results, events = self.detector.process(records)
        detected_at = datetime.now(timezone.utc).isoformat()
        for event in events:
            event["detected_at"] = detected_at

        for record, result in zip(records, results):
            record["detection"] = {k: result[k] for k in (
                "anomalous", "severity", "score", "detectors_fired", "detector_votes",
                "consecutive_windows", "warming_up")}
        self.windows.append(records)
        self.anomaly_store.publish(events)
        self.incident_manager.process(events)

        self.latest_records = records
        self.last_window_end = window_end.isoformat()
        self.windows_processed += 1
        self.anomalies_emitted += len(events)

        summary = ", ".join(f"{e['service']}:{e['severity']}[{'+'.join(e['detectors'])}]" for e in events)
        log.info("window %s..%s | anomalies: %s", window_start.strftime("%H:%M:%S"),
                 window_end.strftime("%H:%M:%S"), summary or "none")
        return records, events

    def _record_stalled_window(self, window_start, window_end, records, stalls):
        """The engine itself was frozen: keep the features, skip judgement and baselines."""
        note = [{"start": s.isoformat(), "end": e.isoformat(), "seconds": round((e - s).total_seconds(), 1)}
                for s, e in stalls]
        for record in records:
            record["detection"] = {"anomalous": False, "severity": "none", "score": 0.0,
                                   "detectors_fired": [], "detector_votes": {}, "consecutive_windows": 0,
                                   "warming_up": False, "skipped": "host_stall", "host_stalls": note}
        self.windows.append(records)
        self.incident_manager.process([])
        self.latest_records = records
        self.last_window_end = window_end.isoformat()
        self.windows_processed += 1
        self.windows_skipped_stall += 1
        log.warning("window %s..%s | skipped: engine host was frozen %s", window_start.strftime("%H:%M:%S"),
                    window_end.strftime("%H:%M:%S"), ", ".join(f"{n['seconds']}s" for n in note))
        return records, []

    def next_windows(self, now=None):
        """Windows that are complete and not processed yet (bounded catch-up)."""
        start, end = self.pipeline.current_window(now)
        if self.last_window_end is None:
            return [(start, end)]
        last = datetime.fromisoformat(self.last_window_end)
        step = timedelta(seconds=settings.WINDOW_SIZE)
        windows = []
        cursor = max(last, end - 8 * step)   # never replay more than 8 windows
        while cursor + step <= end:
            windows.append((cursor, cursor + step))
            cursor += step
        return windows

    def run_forever(self):
        log.info("AIOps engine started (platform=%s, window=%ss, delay=%ss)",
                 settings.PLATFORM, settings.WINDOW_SIZE, settings.INGESTION_DELAY)
        while not self.stop_event.is_set():
            for window_start, window_end in self.next_windows():
                try:
                    self.process_window(window_start, window_end)
                    self.last_error = None
                except Exception as error:
                    self.last_error = f"{type(error).__name__}: {error}"
                    log.exception("Window processing failed")
                    # skip the window so one bad window cannot block the loop
                    self.last_window_end = window_end.isoformat()
            now = time.time()
            next_due = (int(now - settings.INGESTION_DELAY) // settings.WINDOW_SIZE + 1) \
                * settings.WINDOW_SIZE + settings.INGESTION_DELAY
            self.stop_event.wait(max(0.5, next_due - now + 0.2))


def main():
    parser = argparse.ArgumentParser(description="AegisOps AIOps engine")
    parser.add_argument("--once", action="store_true", help="process one window and exit")
    parser.add_argument("--no-api", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    engine = AIOpsEngine()

    if args.once:
        start, end = engine.pipeline.current_window()
        records, events = engine.process_window(start, end)
        for r in records:
            f = r["features"]
            print(f"{r['service']:22s} req={f['request_count']:4d} 5xx={f['server_error_count']:3d} "
                  f"p95={f['latency_p95_ms']} cpu={f['cpu_cores']} mem={f['memory_mb']} "
                  f"-> {r['detection']['severity']}")
        return

    api = None
    if not args.no_api:
        api = ApiServer(engine, settings.API_HOST, settings.API_PORT)
        api.start()

    def stop(*_):
        engine.stop_event.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    engine.run_forever()
    if api:
        api.stop()


if __name__ == "__main__":
    main()

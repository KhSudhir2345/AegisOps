"""
Phase 3 - Step 0: shared feature pipeline.

For every fixed window (default 15 s) and every application service this
builds one feature record from:
  * Elasticsearch logs: request count, 4xx/5xx counts and rates, error and
    warning counts, latency percentiles (p50/p95/p99), event-type counts
    (timeouts, downstream errors, database errors ...), per-pod breakdown,
    versions and new log templates;
  * Prometheus: CPU and memory of the service processes plus a metric-based
    request / 5xx count used as a cross-check;
  * history: lagged values (previous 1-2 windows) and rate of change.
"""

import logging
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np

from app.collectors.elasticsearch_collector import ElasticsearchCollector
from app.collectors.prometheus_collector import PrometheusCollector
from app.config import settings
from app.processing.template_miner import TemplateMiner

log = logging.getLogger(__name__)

ACCESS_EVENTS = {"http_request", "http_client_error", "http_server_error"}
TIMEOUT_EVENTS = {"downstream_timeout", "timeout"}
DOWNSTREAM_EVENTS = {"downstream_error", "downstream_unreachable", "downstream_timeout"}
DB_EVENTS = {"db_connection_error"}

# Features used by the detectors (numeric, "higher is worse").
MONITORED_FEATURES = [
    "server_error_rate",
    "error_log_count",
    "latency_p95_ms",
    "timeout_count",
    "downstream_error_count",
    "db_error_count",
    "cpu_cores",
    "memory_mb",
    "new_template_count",
]

LAGGED_FEATURES = ["server_error_rate", "latency_p95_ms", "error_log_count"]

INFRA_ROUTE_RE = "/health|/ready|/admin/faults|/version|/metrics"


def align_window(now, window_seconds, delay_seconds):
    """Most recent fully-ingested window [start, end)."""
    ts = now.timestamp() - delay_seconds
    end_ts = int(ts) // window_seconds * window_seconds
    end = datetime.fromtimestamp(end_ts, tz=timezone.utc)
    return end - timedelta(seconds=window_seconds), end


def _percentile(values, q):
    return round(float(np.percentile(values, q)), 3) if values else None


def compute_log_features(logs, window_seconds):
    """Pure function: features for one service from its window logs."""

    access = [l for l in logs if l.get("event_type") in ACCESS_EVENTS and not l.get("is_infra")]
    # Logs written before the shared logger existed have no event_type.
    if not access:
        access = [l for l in logs if l.get("status_code") is not None and not l.get("is_infra")
                  and l.get("event_type") is None]

    request_count = len(access)
    server_errors = sum(1 for l in access if isinstance(l.get("status_code"), int) and l["status_code"] >= 500)
    client_errors = sum(1 for l in access if isinstance(l.get("status_code"), int) and 400 <= l["status_code"] < 500)

    latencies = []
    for l in access:
        try:
            value = float(l.get("response_time"))
            if math.isfinite(value) and value >= 0:
                latencies.append(value)
        except (TypeError, ValueError):
            pass

    event_counts = Counter(l.get("event_type") or "untyped" for l in logs if not l.get("is_infra"))
    downstream_by_target = Counter(
        l.get("downstream_service") for l in logs
        if l.get("event_type") in DOWNSTREAM_EVENTS and l.get("downstream_service")
    )

    per_pod = defaultdict(lambda: {"requests": 0, "server_errors": 0, "latencies": []})
    for l in access:
        pod = per_pod[l.get("pod") or "unknown"]
        pod["requests"] += 1
        if isinstance(l.get("status_code"), int) and l["status_code"] >= 500:
            pod["server_errors"] += 1
        if l.get("response_time") is not None:
            pod["latencies"].append(float(l["response_time"]))

    pods = {
        name: {
            "requests": data["requests"],
            "server_errors": data["server_errors"],
            "server_error_rate": round(data["server_errors"] / data["requests"], 4) if data["requests"] else 0.0,
            "latency_p95_ms": _percentile(data["latencies"], 95),
        }
        for name, data in per_pod.items()
    }

    features = {
        "request_count": request_count,
        "request_rate": round(request_count / window_seconds, 4),
        "server_error_count": server_errors,
        "client_error_count": client_errors,
        "server_error_rate": round(server_errors / request_count, 4) if request_count else 0.0,
        "client_error_rate": round(client_errors / request_count, 4) if request_count else 0.0,
        "error_log_count": sum(1 for l in logs if (l.get("level_num") or 0) >= 50 and not l.get("is_infra")),
        "warning_log_count": sum(1 for l in logs if l.get("level_num") == 40 and not l.get("is_infra")),
        "latency_p50_ms": _percentile(latencies, 50),
        "latency_p95_ms": _percentile(latencies, 95),
        "latency_p99_ms": _percentile(latencies, 99),
        "latency_mean_ms": round(float(np.mean(latencies)), 3) if latencies else None,
        "timeout_count": sum(event_counts.get(e, 0) for e in TIMEOUT_EVENTS),
        "downstream_error_count": sum(event_counts.get(e, 0) for e in DOWNSTREAM_EVENTS),
        "db_error_count": sum(event_counts.get(e, 0) for e in DB_EVENTS),
        "internal_error_count": event_counts.get("internal_error", 0),
    }

    context = {
        "event_type_counts": dict(event_counts),
        "downstream_errors_by_target": dict(downstream_by_target),
        "pods": pods,
        "versions": sorted({l.get("version") for l in logs if l.get("version")}),
    }

    return features, context


class FeaturePipeline:

    def __init__(self, es_collector=None, prom_collector=None, services=None,
                 window_seconds=None, delay_seconds=None, template_miner=None):
        self.es = es_collector or ElasticsearchCollector()
        self.prom = prom_collector or PrometheusCollector()
        self.services = services or settings.SERVICES
        self.window_seconds = window_seconds or settings.WINDOW_SIZE
        self.delay_seconds = delay_seconds if delay_seconds is not None else settings.INGESTION_DELAY
        self.templates = template_miner or TemplateMiner(settings.DATA_DIR / "template_state.json")
        self.previous = {}   # service -> list of last 2 feature dicts (for lags)

    def current_window(self, now=None):
        return align_window(now or datetime.now(timezone.utc), self.window_seconds, self.delay_seconds)

    # ------------------------------------------------------------------
    # Prometheus features
    # ------------------------------------------------------------------

    def _prom_by_service(self, promql, at):
        try:
            result = self.prom.query(promql, time=at.timestamp())
        except Exception as error:  # Prometheus is optional for a window
            log.warning("Prometheus query failed (%s): %s", promql, error)
            return {}
        values = {}
        for item in result:
            service = item.get("metric", {}).get("service")
            try:
                value = float(item["value"][1])
            except (KeyError, TypeError, ValueError, IndexError):
                continue
            if service and math.isfinite(value):
                values[service] = value
        return values

    def prometheus_features(self, window_end):
        rng = f"{self.window_seconds + 5}s"
        route = f'route!~"{INFRA_ROUTE_RE}"'
        queries = {
            "cpu_cores": f"max by (service) (rate(process_cpu_seconds_total[{rng}]))",
            "memory_mb": "max by (service) (process_resident_memory_bytes) / 1048576",
            "prom_request_count": f"sum by (service) (increase(http_requests_total{{{route}}}[{self.window_seconds}s]))",
            "prom_server_error_count": (
                f'sum by (service) (increase(http_requests_total{{{route},status_code=~"5.."}}[{self.window_seconds}s]))'
            ),
        }
        results = {name: self._prom_by_service(q, window_end) for name, q in queries.items()}
        return results

    # ------------------------------------------------------------------
    # Build one window
    # ------------------------------------------------------------------

    def build(self, window_start=None, window_end=None):
        if window_start is None or window_end is None:
            window_start, window_end = self.current_window()

        logs = self.es.fetch_logs(window_start, window_end)
        by_service = defaultdict(list)
        for entry in logs:
            if entry.get("service") in self.services:
                by_service[entry["service"]].append(entry)

        template_info = self.templates.observe_window({s: by_service.get(s, []) for s in self.services})
        prom = self.prometheus_features(window_end)

        records = []
        for service in self.services:
            features, context = compute_log_features(by_service.get(service, []), self.window_seconds)

            features["new_template_count"] = len(template_info[service]["new_templates"])
            context["new_templates"] = template_info[service]["new_templates"][:5]

            features["cpu_cores"] = round(prom["cpu_cores"].get(service, 0.0), 5) if prom["cpu_cores"] else None
            mem = prom["memory_mb"].get(service)
            features["memory_mb"] = round(mem, 2) if mem is not None else None
            features["prom_request_count"] = round(prom["prom_request_count"].get(service, 0.0), 2)
            features["prom_server_error_count"] = round(prom["prom_server_error_count"].get(service, 0.0), 2)

            self._add_lags(service, features)

            records.append({
                "service": service,
                "platform": settings.PLATFORM,
                "window_start": window_start.isoformat(),
                "window_end": window_end.isoformat(),
                "features": features,
                "context": context,
            })

        self.templates.save()
        return records

    def _add_lags(self, service, features):
        previous = self.previous.get(service, [])
        for name in LAGGED_FEATURES:
            lag1 = previous[-1].get(name) if len(previous) >= 1 else None
            lag2 = previous[-2].get(name) if len(previous) >= 2 else None
            features[f"{name}_lag1"] = lag1
            features[f"{name}_lag2"] = lag2
            current = features.get(name)
            features[f"{name}_delta"] = (
                round(current - lag1, 4) if current is not None and lag1 is not None else None
            )
        self.previous[service] = (previous + [dict(features)])[-2:]

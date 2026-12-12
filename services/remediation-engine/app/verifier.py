"""
Verification loop (Phase 5.6):
  1. rollout status + pod readiness, with a timeout;
  2. stabilisation period (~2 detection windows);
  3. re-query error rate and p95 latency of every affected service from
     Prometheus and compare with the incident baseline;
  4. outcome: resolved | failed (with the measurements as evidence).
"""

import logging
import math
import time

import requests

log = logging.getLogger(__name__)

INFRA = "/health|/ready|/admin/faults|/version|/metrics"


class PrometheusHealth:

    def __init__(self, base_url):
        self.base_url = base_url
        self.session = requests.Session()

    def _scalar(self, promql):
        response = self.session.get(f"{self.base_url}/api/v1/query", params={"query": promql}, timeout=10)
        response.raise_for_status()
        result = response.json()["data"]["result"]
        if not result:
            return None
        value = float(result[0]["value"][1])
        return value if math.isfinite(value) else None

    def service_health(self, service, window_s):
        sel = f'service="{service}",route!~"{INFRA}"'
        total = self._scalar(f"sum(increase(http_requests_total{{{sel}}}[{window_s}s]))") or 0.0
        errors = self._scalar(f'sum(increase(http_requests_total{{{sel},status_code=~"5.."}}[{window_s}s]))') or 0.0
        p95 = self._scalar(
            f"histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{{{sel}}}[{window_s}s])))")
        return {
            "requests": round(total, 1),
            "server_errors": round(errors, 1),
            "error_rate": round(errors / total, 4) if total > 0 else None,
            "p95_ms": round(p95 * 1000, 1) if p95 is not None else None,
        }


def incident_baselines(incident):
    """Per-service baseline error rate / p95 recorded by the detector."""
    out = {}
    for anomaly in incident.get("anomalies", []):
        base = anomaly.get("baseline") or {}
        entry = out.setdefault(anomaly["service"], {})
        if base.get("server_error_rate") is not None:
            entry["error_rate"] = base["server_error_rate"]
        if base.get("latency_p95_ms") is not None:
            entry["p95_ms"] = base["latency_p95_ms"]
    return out


class Verifier:

    def __init__(self, actions, health, config, sleep=time.sleep):
        self.actions = actions
        self.health = health
        self.cfg = config
        self.sleep = sleep

    def thresholds(self, baseline):
        max_err = max(self.cfg.get("max_error_rate", 0.05), 2 * (baseline.get("error_rate") or 0.0))
        floor = self.cfg.get("latency_floor_ms", 1000)
        max_p95 = max(floor, self.cfg.get("latency_factor", 2.0) * (baseline.get("p95_ms") or 0.0))
        return max_err, max_p95

    def verify(self, deployment, incident, services, dry_run=False):
        started = time.time()
        report = {"deployment": deployment, "checks": []}

        if dry_run:
            report.update(outcome="skipped", reason="dry-run: nothing was changed")
            return report

        ready, status = self.actions.wait_for_rollout(deployment, self.cfg.get("rollout_timeout_seconds", 150))
        report["rollout"] = {"ready": ready, "status": status}
        if not ready:
            report.update(outcome="failed", reason="rollout did not become ready before the timeout")
            return report

        self.sleep(self.cfg.get("stabilization_seconds", 30))

        window = self.cfg.get("measurement_window_seconds", 30)
        baselines = incident_baselines(incident)
        for attempt in range(1, self.cfg.get("max_measurement_attempts", 3) + 1):
            measurements, healthy, enough_traffic = {}, True, True
            for service in services:
                m = self.health.service_health(service, window)
                max_err, max_p95 = self.thresholds(baselines.get(service, {}))
                m["max_error_rate"], m["max_p95_ms"] = round(max_err, 4), round(max_p95, 1)
                if m["requests"] < self.cfg.get("min_requests", 3):
                    enough_traffic = False
                    m["verdict"] = "insufficient_traffic"
                else:
                    ok = (m["error_rate"] or 0.0) <= max_err and (m["p95_ms"] is None or m["p95_ms"] <= max_p95)
                    m["verdict"] = "healthy" if ok else "unhealthy"
                    healthy = healthy and ok
                measurements[service] = m
            report["checks"].append({"attempt": attempt, "measurements": measurements})
            if healthy and enough_traffic:
                report.update(outcome="resolved", reason="rollout ready; error rate and latency back within baseline limits")
                break
            if not healthy and attempt >= 2:
                report.update(outcome="failed", reason="error rate / latency still above baseline limits after the action")
                break
            self.sleep(window)
        else:
            if "outcome" not in report:
                report.update(outcome="failed" if not healthy else "inconclusive",
                              reason="signals did not recover" if not healthy else "not enough traffic to verify")

        report["verification_seconds"] = round(time.time() - started, 1)
        return report

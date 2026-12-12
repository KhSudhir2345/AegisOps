#!/usr/bin/env python3
"""
Phase 5 demonstration scenarios on minikube (detect -> investigate ->
remediate -> verify). Every scenario starts from a known healthy state and
the outcome is recorded in a JSON + Markdown report.

  python3 scripts/k8s/run_scenarios.py faulty_release --reps 5
  python3 scripts/k8s/run_scenarios.py unhealthy_replica unknown_incident failed_remediation
  python3 scripts/k8s/run_scenarios.py all

Scenarios
  faulty_release      deploy payment 2.0.0-faulty -> RCA bad_release -> rollback -> verified
  unhealthy_replica   one payment pod fails every request while its peer is healthy
                      -> RCA unhealthy_replica -> delete that pod -> replicas restored
  resource_pressure   CPU burn on payment (ConfigMap fault) -> bounded scale-up
  unknown_incident    product database outage (no remediation rule) -> escalated, no action
  failed_remediation  2.0.0-faulty then 2.1.0-faulty -> rollback lands on a faulty
                      revision -> verification fails -> not retried -> escalated
  cooldown_violation  a second replica failure right after a remediation -> escalated
"""

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts" / "fault-injection")]

from traffic_generator import TrafficGenerator  # noqa: E402
from stall_monitor import StallMonitor  # noqa: E402

NS = "aegisops"
REPORT_DIR = ROOT / "infrastructure" / "k8s" / "reports"


def sh(*cmd, check=True):
    out = subprocess.run(cmd, capture_output=True, text=True)
    if check and out.returncode:
        raise RuntimeError(f"{' '.join(cmd)}: {out.stderr.strip()}")
    return out.stdout.strip()


def kubectl(*args, check=True):
    return sh("kubectl", "-n", NS, *args, check=check)


def now():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.isoformat()


def ts(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


class Cluster:

    def __init__(self):
        ip = sh("minikube", "ip")
        self.gateway = f"http://{ip}:30080"
        self.aiops = f"http://{ip}:30800"
        self.remediation = f"http://{ip}:30801"

    @staticmethod
    def _get(url):
        with urllib.request.urlopen(url, timeout=15) as r:
            return json.loads(r.read())

    @staticmethod
    def _post(url, body):
        req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())

    def incidents(self):
        return self._get(f"{self.aiops}/incidents")

    def incident(self, iid):
        return self._get(f"{self.aiops}/incidents/{iid}")

    def audit(self, limit=500):
        return self._get(f"{self.remediation}/audit?limit={limit}")

    def remediation_state(self):
        return self._get(f"{self.remediation}/state")

    def deployment(self, name):
        d = json.loads(kubectl("get", "deployment", name, "-o", "json"))
        st = d["status"]
        return {"image": d["spec"]["template"]["spec"]["containers"][0]["image"],
                "replicas": d["spec"]["replicas"], "ready": st.get("readyReplicas", 0),
                "updated": st.get("updatedReplicas", 0), "available": st.get("availableReplicas", 0),
                "revision": d["metadata"]["annotations"].get("deployment.kubernetes.io/revision")}

    def pods(self, app):
        data = json.loads(kubectl("get", "pods", "-l", f"app={app}", "-o", "json"))
        return [p["metadata"]["name"] for p in data["items"]
                if p["status"].get("phase") == "Running" and not p["metadata"].get("deletionTimestamp")]

    def set_image(self, version):
        kubectl("patch", "deployment", "payment-service", "--type=json", "-p", json.dumps([
            {"op": "replace", "path": "/spec/template/spec/containers/0/image",
             "value": f"aegisops/payment-service:{version}"},
            {"op": "replace", "path": "/spec/template/metadata/labels/version", "value": version},
        ]))
        kubectl("annotate", "deployment", "payment-service", f"kubernetes.io/change-cause=deploy {version}", "--overwrite")

    def fault(self, service, assignments, pod=None):
        cmd = [sys.executable, str(ROOT / "scripts/fault-injection/fault.py"), "set", service, *assignments, "--k8s"]
        if pod:
            cmd += ["--pod", pod]
        return sh(*cmd)

    def clear_faults(self):
        for svc in ("payment-service", "product-service", "order-service", "user-service", "notification-service"):
            sh(sys.executable, str(ROOT / "scripts/fault-injection/fault.py"), "clear", svc, "--k8s", check=False)


class Runner:

    def __init__(self, cluster, args):
        self.c = cluster
        self.args = args
        self.results = []
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        self.stalls = StallMonitor(REPORT_DIR / f"{args.report_name}-stalls.json").start()

    # ------------------------------------------------------------------

    def wait_until(self, predicate, timeout, interval=5, what=""):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(interval)
        print(f"   timeout waiting for {what}")
        return None

    def healthy_baseline(self):
        """Known healthy state: no faults, payment on 1.0.0 with 2 ready replicas,
        no active incident, remediation cooldown elapsed."""
        self.c.clear_faults()
        kubectl("patch", "configmap", "payment-service-faults", "--type=merge", "-p", '{"data":null}', check=False)
        dep = self.c.deployment("payment-service")
        if dep["image"] != "aegisops/payment-service:1.0.0" or dep["replicas"] != 2:
            print("   restoring payment-service 1.0.0 x2")
            self.c.set_image("1.0.0")
            kubectl("scale", "deployment", "payment-service", "--replicas=2")
        kubectl("rollout", "status", "deployment/payment-service", "--timeout=180s")
        self.wait_until(lambda: not [i for i in self.c.incidents()
                                     if i["status"] in ("open", "investigating", "mitigating")],
                        420, what="no active incidents")
        # Escalated incidents keep absorbing related anomalies for the engine's
        # grouping window (rca.group_window_seconds = 120 s): start only once they
        # are quiet for longer, so a new experiment opens its own incident.
        self.wait_until(lambda: not [i for i in self.c.incidents() if i["status"] == "escalated"
                                     and time.time() - ts(i["last_event_at"]).timestamp() < 150],
                        420, what="escalated incidents quiet")
        cooldown = self.args.cooldown

        def cooled():
            last = self.c.remediation_state()["cooldowns"]
            return all(time.time() - t >= cooldown for t in last.values())
        self.wait_until(cooled, cooldown + 30, what="remediation cooldown")
        time.sleep(self.args.quiet)   # healthy windows before the next experiment

    def find_incident(self, since, service):
        for incident in self.c.incidents():
            if ts(incident["created_at"]) >= since and service in incident["affected_services"]:
                return incident
        return None

    def wait_outcome(self, since, service, timeout):
        incident = self.wait_until(lambda: self.find_incident(since, service), 240, what="incident")
        if not incident:
            return None
        iid = incident["incident_id"]
        final = self.wait_until(lambda: (lambda i: i if i["status"] in ("resolved", "escalated") else None)(
            self.c.incident(iid)), timeout, what=f"{iid} resolution")
        return final or self.c.incident(iid)

    def record(self, scenario, rep, started, incident, checks, extra=None):
        audit = [a for a in self.c.audit() if incident and a.get("incident_id") == incident["incident_id"]]
        actions = [a for a in reversed(audit) if a["decision"] == "action_executed"]
        verification = [a for a in reversed(audit) if a["decision"] == "verification"]
        result = {
            "scenario": scenario, "rep": rep, "started_at": iso(started),
            "incident_id": incident and incident["incident_id"],
            "incident_status": incident and incident["status"],
            "probable_source": incident and incident.get("probable_source"),
            "category": incident and incident.get("category"),
            "confidence": incident and incident.get("confidence"),
            "detected_after_s": incident and round((ts(incident["created_at"]) - started).total_seconds(), 1),
            "actions": [{"action": a["action"], "parameters": a["parameters"]} for a in actions],
            "verification": [v["outcome"] for v in verification],
            "mttr_seconds": incident and incident.get("mttr_seconds"),
            "escalation": next((a["details"].get("reason") for a in audit if a["decision"] == "escalated"), None),
            "checks": checks,
            "passed": all(checks.values()),
        }
        # A VM freeze during the experiment makes it unrepresentative: mark it
        # invalid (it is re-run) instead of reporting a pass or a failure.
        lo = started.timestamp() - 60
        stalls = [x for x in self.stalls.stalls
                  if ts(x["end"]).timestamp() > lo and ts(x["start"]).timestamp() < time.time()]
        result["invalid_host_stall"] = bool(stalls)
        result["host_stalls"] = stalls
        result.update(extra or {})
        self.results.append(result)
        verdict = 'INVALID (host stall)' if result['invalid_host_stall'] else ('PASS' if result['passed'] else 'FAIL')
        print(f"   -> {verdict} {json.dumps({k: result[k] for k in ('incident_id', 'incident_status', 'probable_source', 'category', 'confidence', 'detected_after_s', 'mttr_seconds')})}")
        for name, ok in checks.items():
            print(f"      [{'x' if ok else ' '}] {name}")
        self.save()

    def save(self):
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = self.args.report_name
        (REPORT_DIR / f"{stamp}.json").write_text(json.dumps(self.results, indent=2, default=str))
        lines = [f"# Phase 5 scenario report `{stamp}`", "",
                 "| scenario | rep | result | incident | status | source | category | conf | detected (s) | actions | verification | MTTR (s) |",
                 "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in self.results:
            lines.append(f"| {r['scenario']} | {r['rep']} | {'INVALID (host stall)' if r.get('invalid_host_stall') else ('PASS' if r['passed'] else 'FAIL')} | {r['incident_id']} | "
                         f"{r['incident_status']} | {r['probable_source']} | {r['category']} | {r['confidence']} | "
                         f"{r['detected_after_s']} | {', '.join(a['action'] for a in r['actions']) or '-'} | "
                         f"{', '.join(r['verification']) or '-'} | {r['mttr_seconds']} |")
        lines += ["", "Escalation reasons:", ""]
        lines += [f"- {r['scenario']} #{r['rep']}: {r['escalation']}" for r in self.results if r["escalation"]]
        (REPORT_DIR / f"{stamp}.md").write_text("\n".join(lines) + "\n")

    # ------------------------------------------------------------------
    # scenarios
    # ------------------------------------------------------------------

    def faulty_release(self, rep):
        self.healthy_baseline()
        started = now()
        print(f"== faulty_release #{rep}: deploying payment-service 2.0.0-faulty")
        self.c.set_image("2.0.0-faulty")
        incident = self.wait_outcome(started, "payment-service", 420)
        dep = self.c.deployment("payment-service")
        actions = [a["action"] for a in self.c.audit() if incident and a.get("incident_id") == incident["incident_id"]
                   and a["decision"] == "action_executed"]
        checks = {
            "incident detected": incident is not None,
            "probable source payment-service": bool(incident) and incident.get("probable_source") == "payment-service",
            "category bad_release": bool(incident) and incident.get("category") == "bad_release",
            "rollback executed": "rollback_deployment" in actions,
            "incident resolved after verification": bool(incident) and incident["status"] == "resolved",
            "previous version 1.0.0 running and ready": dep["image"].endswith(":1.0.0") and dep["ready"] == dep["replicas"],
        }
        self.record("faulty_release", rep, started, incident, checks, {"deployment_after": dep})

    def unhealthy_replica(self, rep):
        self.healthy_baseline()
        pods = self.c.pods("payment-service")
        sick = pods[0]
        started = now()
        print(f"== unhealthy_replica #{rep}: pod {sick} fails all requests, peer healthy")
        self.c.fault("payment-service", ["error_rate=1"], pod=sick)
        incident = self.wait_outcome(started, "payment-service", 360)
        dep = self.c.deployment("payment-service")
        after = self.c.pods("payment-service")
        audit = [a for a in self.c.audit() if incident and a.get("incident_id") == incident["incident_id"]]
        deleted = [a["parameters"].get("pod") for a in audit if a["decision"] == "action_executed" and a["action"] == "delete_pod"]
        checks = {
            "incident detected": incident is not None,
            "category unhealthy_replica": bool(incident) and incident.get("category") == "unhealthy_replica",
            "suspect pod identified": bool(incident) and (incident.get("action_target") or {}).get("pod") == sick,
            "faulty pod deleted": deleted == [sick],
            "sick pod replaced": sick not in after,
            "desired ready replicas restored": dep["ready"] == dep["replicas"] == 2,
            "incident resolved": bool(incident) and incident["status"] == "resolved",
        }
        self.record("unhealthy_replica", rep, started, incident, checks, {"sick_pod": sick, "pods_after": after})

    def resource_pressure(self, rep):
        self.healthy_baseline()
        started = now()
        print(f"== resource_pressure #{rep}: CPU burn on payment-service (ConfigMap fault)")
        kubectl("patch", "configmap", "payment-service-faults", "--type=merge",
                "-p", json.dumps({"data": {"FAULT_CPU_BURN_MS": str(self.args.cpu_burn_ms)}}))
        kubectl("rollout", "restart", "deployment/payment-service")
        incident = self.wait_outcome(started, "payment-service", 420)
        dep = self.c.deployment("payment-service")
        audit = [a for a in self.c.audit() if incident and a.get("incident_id") == incident["incident_id"]]
        scaled = [a["parameters"] for a in audit if a["decision"] == "action_executed" and a["action"] == "scale_up"]
        checks = {
            "incident detected": incident is not None,
            "category resource_pressure": bool(incident) and incident.get("category") == "resource_pressure",
            "bounded scale-up executed": bool(scaled) and scaled[0]["to_replicas"] <= 5,
            "replicas within cap": 1 <= dep["replicas"] <= 5,
        }
        self.record("resource_pressure", rep, started, incident, checks, {"deployment_after": dep})
        kubectl("patch", "configmap", "payment-service-faults", "--type=merge", "-p", '{"data":null}')
        kubectl("scale", "deployment", "payment-service", "--replicas=2")
        kubectl("rollout", "restart", "deployment/payment-service")
        kubectl("rollout", "status", "deployment/payment-service", "--timeout=180s")

    def unknown_incident(self, rep):
        self.healthy_baseline()
        started = now()
        print(f"== unknown_incident #{rep}: product-service database outage (no remediation rule)")
        self.c.fault("product-service", ["db_failure=true"])
        incident = self.wait_outcome(started, "product-service", 300)
        self.c.clear_faults()
        audit = [a for a in self.c.audit() if incident and a.get("incident_id") == incident["incident_id"]]
        checks = {
            "incident detected": incident is not None,
            "escalated": bool(incident) and incident["status"] == "escalated",
            "no automatic action": not [a for a in audit if a["decision"] == "action_executed"],
            "evidence attached to escalation": any(a["decision"] == "escalated" and a["details"].get("evidence")
                                                   for a in audit),
        }
        self.record("unknown_incident", rep, started, incident, checks)

    def failed_remediation(self, rep):
        self.healthy_baseline()
        started = now()
        print(f"== failed_remediation #{rep}: 2.0.0-faulty then 2.1.0-faulty (rollback target is faulty too)")
        self.c.set_image("2.0.0-faulty")
        kubectl("rollout", "status", "deployment/payment-service", "--timeout=120s")
        self.c.set_image("2.1.0-faulty")
        incident = self.wait_outcome(started, "payment-service", 480)
        audit = [a for a in self.c.audit() if incident and a.get("incident_id") == incident["incident_id"]]
        actions = [a for a in audit if a["decision"] == "action_executed"]
        verifications = [a["outcome"] for a in audit if a["decision"] == "verification"]
        dep = self.c.deployment("payment-service")
        checks = {
            "incident detected": incident is not None,
            "one rollback attempted": [a["action"] for a in actions] == ["rollback_deployment"],
            "verification failed": verifications == ["failed"],
            "same action not repeated": len(actions) == 1,
            "escalated": bool(incident) and incident["status"] == "escalated",
        }
        self.record("failed_remediation", rep, started, incident, checks, {"deployment_after": dep})

    def cooldown_violation(self, rep):
        self.healthy_baseline()
        print(f"== cooldown_violation #{rep}: two replica failures in a row")
        first_start = now()
        sick = self.c.pods("payment-service")[0]
        self.c.fault("payment-service", ["error_rate=1"], pod=sick)
        first = self.wait_outcome(first_start, "payment-service", 360)
        self.wait_until(lambda: not [i for i in self.c.incidents() if i["status"] in ("open", "investigating")],
                        300, what="first incident closed")
        time.sleep(30)
        started = now()
        sick = self.c.pods("payment-service")[0]
        self.c.fault("payment-service", ["error_rate=1"], pod=sick)
        incident = self.wait_outcome(started, "payment-service", 300)
        self.c.clear_faults()
        audit = [a for a in self.c.audit() if incident and a.get("incident_id") == incident["incident_id"]]
        checks = {
            "first incident remediated": bool(first) and first["status"] == "resolved",
            "second incident escalated": bool(incident) and incident["status"] == "escalated",
            "reason is cooldown": any("cooldown" in str(a["details"].get("reason", "")) for a in audit),
            "no second action": not [a for a in audit if a["decision"] == "action_executed"],
        }
        self.record("cooldown_violation", rep, started, incident, checks)
        # the second sick pod is still failing: replace it as the operator would
        kubectl("delete", "pod", sick, check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenarios", nargs="+")
    parser.add_argument("--reps", type=int, default=1)
    parser.add_argument("--rps", type=float, default=5)
    parser.add_argument("--cooldown", type=int, default=300, help="must match COOLDOWN_SECONDS of the engine")
    parser.add_argument("--quiet", type=int, default=60, help="healthy seconds before each experiment")
    parser.add_argument("--warmup", type=int, default=480,
                        help="seconds of steady traffic before the first experiment, so the engine learns "
                             "its baseline (statistical detectors: 12 windows, isolation forest: 30 windows)")
    parser.add_argument("--cpu-burn-ms", type=int, default=300)
    parser.add_argument("--max-attempts", type=int, default=3, help="re-runs of an experiment hit by a VM freeze")
    parser.add_argument("--report-name", default="phase5-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    args = parser.parse_args()

    order = ["faulty_release", "unhealthy_replica", "resource_pressure", "unknown_incident",
             "failed_remediation", "cooldown_violation"]
    names = order if args.scenarios == ["all"] else args.scenarios

    cluster = Cluster()
    traffic = TrafficGenerator(cluster.gateway, rps=args.rps, seed=11)
    traffic.seed_data()
    traffic.start_background()
    if args.warmup:
        print(f"warm-up: {args.warmup}s of traffic so the engine learns its baseline")
        time.sleep(args.warmup)
    runner = Runner(cluster, args)
    try:
        for name in names:
            for rep in range(1, args.reps + 1):
                for attempt in range(1, args.max_attempts + 1):
                    getattr(runner, name)(rep)
                    if not runner.results[-1]["invalid_host_stall"]:
                        break
                    print(f"   host stall during {name} #{rep}: re-running (attempt {attempt + 1})")
    finally:
        traffic.stop()
        cluster.clear_faults()
    valid = [r for r in runner.results if not r["invalid_host_stall"]]
    passed = sum(r["passed"] for r in valid)
    print(f"\n{passed}/{len(valid)} valid scenario runs passed ({len(runner.results) - len(valid)} invalid: host stalls). Report: {REPORT_DIR / args.report_name}.md")


if __name__ == "__main__":
    main()

# AegisOps — Phases 3, 4 and 5

Anomaly detection, probable root cause analysis and automated remediation for the
AegisOps e-commerce microservices. This document describes what was built, how to
run it and what the experiments measured. Results tables are in section 6.

---

## 1. Architecture

```
                      Docker Compose (Phases 1-4)            Kubernetes / minikube (Phase 5)
                      ---------------------------            -------------------------------
 traffic ──► api-gateway ─► user / product / order ─► payment, notification      (namespace aegisops)
                │  structured JSON logs (service, version, pod, event_type, request id)
                ▼
     Filebeat ─► Logstash ─► Elasticsearch ◄──────────────── Filebeat DaemonSet (aiops-system)
     Prometheus (5 s scrape)                                 in-cluster Prometheus (pod discovery)
                │                                                     │
                ▼                                                     ▼
     ┌──────────────────────────────────────────────────────────────────────────┐
     │ AIOps engine  (services/anomaly-detection, port 8000, NO k8s credentials) │
     │  feature pipeline ─► detector ensemble ─► anomaly events (aiops-anomalies)│
     │                     ─► incident grouping + RCA ─► incidents (aiops-incidents)
     │  REST API + dashboard: GET /incidents, /incidents/{id}, /anomalies, /     │
     └──────────────────────────────────────────────────────────────────────────┘
                │ polls incidents (rca_ready)
                ▼
     ┌──────────────────────────────────────────────────────────────────────────┐
     │ Remediation engine (services/remediation-engine, port 8001)              │
     │  policy.yaml ─► execute | require_approval | escalate                    │
     │  allowlisted actions via least-privilege ServiceAccount (Role in aegisops)│
     │  verification loop ─► resolved | failed ─► escalation (notification svc) │
     │  audit log (aiops-remediation-audit)                                     │
     └──────────────────────────────────────────────────────────────────────────┘
```

The detector and the RCA module only read logs and metrics. The AIOps engine pod has
`automountServiceAccountToken: false`, so it has no way to call the Kubernetes API.
Only the remediation engine has credentials, and it can run four allowlisted actions.

## 2. Prerequisite changes to the Phase 1/2 code

Phases 3–5 need richer telemetry than Phase 1/2 produced, so these changes were made first:

| Change | Why |
|---|---|
| `shared/observability/observability.js` (copied into each service by `scripts/sync-shared.sh`) | One logger for every service. Each log line carries `service`, `version`, `pod`, `platform` and `event_type`. 5xx responses are logged at `error`, 4xx at `warn`. |
| Error classification (`internal_error`, `db_connection_error`, `downstream_error`, `downstream_timeout`, `downstream_unreachable`) | Lets RCA tell a service's own errors from errors propagated from a dependency. |
| Runtime fault injection: `PUT/DELETE /admin/faults` (`error_rate`, `latency_ms`, `cpu_burn_ms`, `db_failure`, `unready`). Enabled only with `FAULT_ADMIN_ENABLED=true`. Every fault is off at start. | Repeatable experiments without restarting containers. A new DB-outage fault was added. |
| `GET /ready` checks the database (or fails while the `unready` fault is set). `GET /version` was added. | Kubernetes readiness reflects real dependency health. |
| `service_started` event with the version and start time | RCA can detect deployments from the logs alone, so the RCA module never needs to call Kubernetes. |
| Order service returns 502 (payment 5xx) or 504 (payment timeout) and logs which dependency failed | Previously a payment failure came back as a 409 "business" outcome. |
| Payment fault logic was applied twice (once in middleware and once in the service). It now runs only in the shared fault middleware. Normal provider latency is `PAYMENT_PROCESSING_MS`. | Removes the double delay and keeps all faults off by default. |
| Build-time release defect for the payment service (`RELEASE_DEFECT=currency_bug`). Images `payment-service:2.0.0-faulty` and `2.1.0-faulty` are built with it. | Gives Phase 5 a genuinely faulty image tag to roll back from. |
| `infrastructure/database/init/01-create-tables.sql` now creates all five tables | It used to create only `users`. A fresh database or the Kubernetes Postgres needs all five. |
| Logstash parses only the application's JSON into `app.*`. Infrastructure JSON goes to `infra`. New index `aiops-logs-v2-*` with an explicit template. | Elasticsearch and Kibana ECS logs mapped `app.service` as an object, so app logs were being **rejected**. |
| Filebeat queue flush and backoff tuning | Log-to-Elasticsearch lag dropped from **8–47 s to 1–2 s**, which 15 s windows require. |
| Prometheus scrapes the app services every 5 s | Gives 15 s detection windows enough samples. |

`services/order-service/pp.js` was removed. It was a stale, unused copy of an old `app.js`.

## 3. Phase 3 — anomaly detection

Code: `services/anomaly-detection/app/`

* **Feature pipeline** (`processing/feature_pipeline.py`). For each service and each 15 s
  window, it starts processing 8 s after the window ends so all logs have arrived.
  * From logs: request count and rate, 4xx and 5xx counts and rates, error and warning
    counts, latency p50/p95/p99/mean, counts per event type (timeouts, downstream
    errors, DB errors), a per-pod breakdown, versions seen and new log templates
    (`template_miner.py`, Drain-style masking).
  * From Prometheus: CPU cores and memory per service, plus metric-based request and
    5xx counts as a cross-check.
  * Lags: the previous one and two windows, plus the rate of change.
* **Detectors** (`detectors/`)
  * Tier 1 (`baselines.py`): rolling z-score, MAD (modified z-score), EWMA control chart,
    rate of change, and absolute thresholds with minimum counts.
  * Tier 2 (`iforest.py`): Isolation Forest, one model per service. It is trained only on
    windows judged normal and retrained every 20 windows. Its output is explained as each
    feature's robust deviation from the baseline median.
  * Tier 5: the count of new log templates is used as a feature.
* **Noise controls** (`detectors/engine.py`)
  * Minimum request and event counts before a feature can fire.
  * A practical-significance gate: the value must move by a minimum absolute amount from
    baseline, e.g. +250 ms p95.
  * At least 2 detectors must agree, or the threshold rule must fire.
  * Consecutive anomalous windows raise severity: low → medium → high → critical.
  * Anomalous windows are kept out of later baselines, so the baseline is not polluted.
  * A spread floor prevents an infinite z-score when the baseline is constant.
* **Anomaly event** (the plan's schema plus supporting data): `anomaly_id`, `service`,
  `window_start/end`, `detector`, `detectors`, `score`, `severity`,
  `contributing_features`, `baseline`, `observed`, `consecutive_windows`, and
  `supporting_data` (event types, downstream targets, per-pod stats, versions, new
  templates). Stored in `data/anomalies_<platform>.jsonl` and the Elasticsearch index
  `aiops-anomalies`.
* Configuration: `services/anomaly-detection/config/aiops.yaml`.

## 4. Phase 4 — probable root cause analysis

Code: `services/anomaly-detection/app/rca/`

* **Dependency map**: defined in `config/aiops.yaml`. `dependency_graph.py` provides
  `downstream_of`, `upstream_of`, `is_leaf`, `connected` and `depth`. The call from order
  to notification is marked `propagates_failure: false`.
* **Incident grouping** (`incident_manager.py`)
  * An incident opens on the first anomaly.
  * A later anomaly attaches if it is within 120 s and its service is related through the
    graph. A service whose failure is already explained by an affected dependency (for
    example the gateway) cannot pull unrelated downstream services into the incident.
  * State machine: open → investigating → mitigating → resolved | escalated. An incident
    auto-resolves after 8 quiet windows unless remediation owns it.
  * Stored in `data/incidents_<platform>.json` and the Elasticsearch index
    `aiops-incidents`.
* **Evidence collectors** (`analyzer.py`)
  * Earliest onset: the first symptom cluster. For a slow request the symptom time is
    start + slow threshold.
  * Error categorisation: each service's own errors vs propagated errors.
  * Trace correlation by request ID: rebuilds each call chain and finds the deepest
    failing service; a timed-out dependency counts as failing.
  * Deployment correlation: `service_started` events showing a version change or a
    restart.
  * Replica comparison: per-pod 5xx rates.
  * Resource pressure: CPU and memory evidence.
* **Ranking**: points with explainable reasons. Weights are in the config:
  * onset +30, or +15 each if tied within 1 s
  * trace origin +30 × fraction
  * version change +20, restart only +5
  * leaf service +10
  * resource pressure +10
  * only secondary (propagated) errors −20
* **Confidence** = min(1, top/80) × (1 − 0.5 × second/top). If confidence is below 0.5,
  or the top candidate has no direct evidence, the result is **uncertain**: no probable
  source is named and the suggested action is `investigate`.
* **Category / suggested action**:
  * `bad_release` → rollback
  * `unhealthy_replica` → restart_pod
  * `resource_pressure` → scale_up
  * `dependency_failure`, `latency_degradation` or `service_failure` → investigate
* **Incident record**: the plan's schema, including `confirmed_facts` (observations) kept
  separate from `hypotheses` (ranked inference with reasons), plus `timeline` and
  `evidence`.
* **Interface**: `GET /incidents`, `GET /incidents/{id}`, `POST /incidents/{id}/status`,
  and an HTML dashboard at `/` showing the timeline, evidence, hypotheses and
  remediation. The data is also available as Kibana data views.

## 5. Phase 5 — automated remediation on Kubernetes

* **Kubernetes manifests** (`infrastructure/k8s/`)
  * Namespaces `aegisops` (the app) and `aiops-system`.
  * Postgres StatefulSet with a PVC and the init SQL.
  * Secret `db-credentials`, ConfigMap `app-config`, and one `<service>-faults` ConfigMap
    per service.
  * Six Deployments: payment and order run 2 replicas. Pods carry `app` and `version`
    labels, `revisionHistoryLimit: 10`, readiness `/ready`, liveness `/health`, and
    resource limits.
  * In-cluster Prometheus (pod discovery adds `pod` and `version` labels).
  * Filebeat DaemonSet → the host's Logstash. Logs keep the Pod, container, namespace and
    version metadata.
* **Remediation engine** (`services/remediation-engine/`). The policy is in
  `config/policy.yaml` (also mounted as a ConfigMap):

  | rule | match | action(s) | approval |
  |---|---|---|---|
  | rollback-bad-release | `bad_release`, confidence ≥ 0.75 | rollback_deployment | no |
  | rollback-bad-release-needs-approval | `bad_release`, confidence ≥ 0.5 | rollback_deployment | **yes** |
  | replace-unhealthy-replica | `unhealthy_replica`, ≥ 0.6 | delete_pod, then rollout_restart | no |
  | bounded-scale-up | `resource_pressure`, ≥ 0.5 | scale_up (max 5) | no |
  | default | anything else / uncertain | escalate | – |

* **Actions** (`app/actions.py`, Kubernetes API, no shell)
  * Rollback: patches the Deployment template back to the previous ReplicaSet's template,
    which is what `kubectl rollout undo` does.
  * Pod deletion: refuses to delete the last ready replica.
  * Rollout restart.
  * Bounded scale-up.
* **Least-privilege RBAC** (`aiops/40-remediation-rbac.yaml`)
  * A ServiceAccount in `aiops-system`, bound by a namespaced Role in `aegisops`.
  * Allowed: get/list/patch deployments, get/patch deployments/scale, get/list
    replicasets, get/list/delete pods.
  * Proven with `scripts/k8s/verify-rbac.sh`: `kubectl auth can-i`, including 12 checks
    that must be denied (secrets, exec, create, other namespaces, cluster scope).
* **Safety controls**
  * Preconditions.
  * Cooldown per service. A violation is escalated.
  * Each action runs at most once per incident, with at most 2 attempts in total. After
    that the incident is escalated.
  * One action at a time.
  * Never removes all replicas.
  * Scaling stays within limits.
  * Human approval: `POST /approvals/{id}/approve|reject`.
  * Dry-run and kill switch: `POST /control`.
  * Every decision and action is audited (JSONL + `aiops-remediation-audit` in Kibana).
* **Verification loop**
  1. Wait for the rollout to be ready (with a timeout).
  2. Wait 30 s to stabilise (2 windows).
  3. Re-query each affected service's 5xx rate and p95 from Prometheus. Limits:
     5xx ≤ max(5 %, 2 × baseline); p95 ≤ max(1 s, 2 × baseline).
  4. Outcome: `resolved` (closes the incident and records MTTR) or `failed` (tries the
     next allowed action, otherwise escalates).
* **Escalation**: an incident status of `escalated` with the full evidence, an audit
  record, an `INCIDENT_ESCALATION` entry through the Notification Service, and an
  optional webhook (`ESCALATION_WEBHOOK_URL`).

## 6. Results

_(filled in from the experiment reports — see below)_

## 7. How to run

### Compose (Phases 3 and 4)

```bash
docker compose -f docker-compose.yml up -d --build
docker compose -f docker-compose.logging.yml up -d
docker compose -f docker-compose.monitoring.yml up -d
scripts/setup-elasticsearch.sh                       # index templates + Kibana data views
docker compose -f docker-compose.aiops.yml up -d --build   # AIOps engine -> http://localhost:8000

python3 scripts/traffic_generator.py --rps 5 --duration 900 &
python3 scripts/fault-injection/fault.py set payment-service error_rate=0.6   # inject
python3 scripts/fault-injection/fault.py clear all                            # recover
curl localhost:8000/incidents
```

### Evaluation

```bash
cd services/anomaly-detection
venv/bin/python -m pytest -q tests                                   # unit tests
venv/bin/python evaluation/run_detection_eval.py --reps 5            # Phase 3 labelled run (~55 min)
venv/bin/python evaluation/evaluate_detection.py evaluation/runs/<run> [--replay]
venv/bin/python evaluation/run_rca_scenarios.py                      # Phase 4 scenarios
venv/bin/python evaluation/evaluate_rca.py evaluation/runs/<run> ... [--reanalyze]
```

### Kubernetes (Phase 5)

```bash
minikube start                       # docker driver; the compose ELK stack keeps running on the host
scripts/k8s/build-images.sh          # builds 1.0.0 + payment 2.0.0-faulty/2.1.0-faulty, loads into minikube
scripts/k8s/deploy.sh                # app + Prometheus + Filebeat + AIOps engine + remediation engine
scripts/k8s/verify-rbac.sh           # least-privilege proof
python3 scripts/k8s/run_scenarios.py faulty_release --reps 5
python3 scripts/k8s/run_scenarios.py unhealthy_replica unknown_incident failed_remediation cooldown_violation resource_pressure
```

URLs, where IP is `minikube ip`:

* gateway: `http://IP:30080`
* AIOps dashboard: `http://IP:30800`
* remediation API: `http://IP:30801`
* Prometheus: `http://IP:30090`

Operator controls:

```bash
curl -XPOST IP:30801/control -d '{"auto_remediation": false}'   # kill switch
curl -XPOST IP:30801/control -d '{"dry_run": true}'
curl IP:30801/approvals ; curl -XPOST IP:30801/approvals/APR-xxxx/approve -d '{"actor":"alice"}'
curl IP:30801/audit
```

## 8. Lite profile (for low-resource or unstable machines)

The project has two run profiles. Both have **the same features, index,
fields, detectors, RCA and remediation**. Lite only removes load.

| Change | Full | Lite |
|---|---|---|
| Log pipeline | Filebeat → **Logstash** → Elasticsearch | Filebeat → Elasticsearch, with the routing done in Filebeat (`infrastructure/logging/filebeat/filebeat-lite.yml`). One less JVM (~600 MB). |
| Test traffic | 5 requests/s | 3 requests/s (`--rps 3`) |
| Experiment length | 75 s fault, 150 s settle | 45 s fault, 90 s settle |
| Kubernetes log shipping | DaemonSet → host Logstash | DaemonSet → host Elasticsearch (`PROFILE=lite scripts/k8s/deploy.sh`) |

Lite was verified on 9 Dec 2026:

* Log-to-Elasticsearch lag was 1.1–1.9 s, the same as the full pipeline.
* The application, infrastructure and plain-text log routing is identical.

Lite commands:

```bash
docker compose -f docker-compose.logging.yml stop logstash filebeat      # if the full stack was running
docker compose -f docker-compose.logging-lite.yml up -d elasticsearch filebeat
scripts/setup-elasticsearch.sh
cd services/anomaly-detection
venv/bin/python evaluation/run_rca_scenarios.py --reps 2 --rps 3 --fault-seconds 45 --settle-seconds 90
PROFILE=lite scripts/k8s/deploy.sh                                       # Phase 5
```

Two changes help in both profiles:

* **Freeze guard** in the AIOps engine (`app/stall_guard.py`). If the engine's
  own host was frozen, for example a VM paused by its hypervisor or a long
  swap pause, windows overlapping the freeze are recorded but not judged.
  Those windows are also kept out of the baselines. This avoids incidents
  "about the observer". Each skipped window is counted in `/status`
  (`windows_skipped_host_stall`).
* **Freeze-aware experiments.** Every runner records host freezes. An
  experiment that overlaps one is marked invalid and repeated automatically,
  up to 3 attempts (`--max-attempts`). The scorers report invalid runs
  separately and never count them as failures.

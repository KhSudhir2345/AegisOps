<!-- AegisOps — Project Report -->

<div class="cover">
<div class="t1">AegisOps</div>
<div class="t2">An Intelligent AIOps Platform<br/>Project Report</div>
<div class="t3">Anomaly detection · Probable root cause analysis · Automated remediation on Kubernetes<br/>Phases 1–5 · Results as of 12 December 2026</div>
<div class="box">
<b>In one paragraph.</b> AegisOps watches a small e-commerce application made of six microservices. It reads the application's
logs and metrics every 15 seconds and finds unusual behaviour automatically. It then groups the related symptoms into one
incident, works out which service most probably caused it and why, and on Kubernetes fixes the safe, well-understood cases by
itself: a rollback, a pod replacement or a bounded scale-up. Afterwards it checks that the fix really worked. Everything it
cannot fix safely goes to a human, with the evidence attached. In the final experiments it found <b>every injected fault</b>,
named the right cause in <b>30 of 30</b> root-cause scenario runs and passed <b>15 of 15</b> self-healing scenario runs.
</div>
</div>

<h1 class="first">Contents</h1>

[TOC]

# 1. Summary of results

| Phase | What was built | How it was tested | Result |
|---|---|---|---|
| 1 Application | 6 Node.js microservices + PostgreSQL, Docker Compose, runtime fault injection | Order workflow end to end; fault switches | Working; also passes the post-deployment smoke test on Kubernetes |
| 2 Observability | Structured JSON logs → Filebeat → Logstash → Elasticsearch/Kibana; Prometheus | Log delay measured; one request traced across services | Logs searchable 1–2 s after they are written |
| 3 Anomaly detection | Python engine: 15 s feature windows, 6 detectors, ensemble with noise controls | 14 labelled fault injections in 3 fault types | **14/14 detected**; median delay 12–20 s; precision 0.95 |
| 4 Root cause analysis | Incident grouping, evidence collection, explainable ranking, "uncertain" answer | 6 scenarios × 5 repetitions with a strict scorer | **30/30 correct**; median 15 s from fault to incident |
| 5 Remediation | Kubernetes deployment, policy-driven remediation engine, least-privilege RBAC, verification | 6 scenarios on minikube, 15 runs; 20 RBAC checks | **15/15 passed**; **20/20 RBAC checks**; recovery 96–137 s |
| Unit tests | — | pytest | **27/27** (AIOps engine), **16/16** (remediation engine) |
| 6 CI/CD | Not started yet | — | A separate step-by-step guide has been written |

The Phase 5 results come from the final code. The live Phase 4 run was made just before the Phase 5 fixes. Its recorded data was then replayed through the final engine, and the result is still 30/30. The Phase 3 numbers come from an earlier run on a VirtualBox VM (section 6.4 explains what that means).

# 2. What AegisOps does

## 2.1 The problem

A microservice application fails in confusing ways. When the payment service breaks, the order service and the API gateway also start returning errors. An operator looking at dashboards sees three services in trouble and must work out which one *started* it. Only then can they decide what to do: roll back a release, restart a pod, add capacity, or call a database administrator. AegisOps automates that chain: **detect → investigate → decide → act → verify**. It is careful to act only when the evidence is strong and the action is safe.

## 2.2 The parts

```
  Users / traffic generator
          │  HTTP
          ▼
   API gateway ─-> user · product · order ─-> payment · notification        (the monitored application)
          │            every line logged as JSON: service, version, pod, event type, request id
          ▼
   Filebeat -> Logstash -> Elasticsearch (+ Kibana)      Prometheus (CPU, memory, requests; every 5 s)
          │                                                  │
          └────────────────────────┬─────────────────────────┘
                                   ▼
     ┌─────────────────────── AIOps engine (read-only) ────────────────────────┐
     │ 1 features every 15 s -> 2 six detectors + ensemble -> anomaly events   │
     │ 3 group anomalies into incidents -> 4 root cause analysis with evidence │
     │ REST API + web dashboard                                                │
     └──────────────────────────────┬──────────────────────────────────────────┘
                                    ▼ polls incidents
     ┌──────────────────────── Remediation engine ─────────────────────────────┐
     │ policy (allowlist) -> act / ask for approval / escalate                 │
     │ Kubernetes actions with a least-privilege account -> verify -> audit    │
     └─────────────────────────────────────────────────────────────────────────┘
```

| Component | Technology | Role |
|---|---|---|
| API gateway, user, product, order, payment, notification services | Node.js 22, Express, PostgreSQL 17 | The application being monitored (a test environment, deliberately small) |
| Shared observability module | Node.js (`shared/observability/observability.js`) | Same JSON log format, request IDs, health checks and fault switches in every service |
| Log pipeline | Filebeat, Logstash, Elasticsearch 8.17, Kibana | Central, searchable logs |
| Metrics | Prometheus | CPU, memory, request counts and latency per service and pod |
| AIOps engine | Python 3.11, NumPy, pandas, scikit-learn | Feature extraction, anomaly detection, incident grouping, root cause analysis, API and dashboard |
| Remediation engine | Python 3.11, official Kubernetes client | Policy decisions, Kubernetes actions, verification, escalation, audit |
| Platform | Docker Compose (Phases 1–4); Kubernetes on minikube (Phase 5) | Runs everything |

## 2.3 Design principles

* **The analysis side cannot change anything.** The AIOps engine reads logs and metrics only. On Kubernetes its pod has no API token at all.
* **Only allowlisted actions.** The remediation engine knows four actions (rollback, delete pod, rollout restart, bounded scale-up). It can run them only on six named Deployments, with a Kubernetes account that cannot do anything else.
* **Explainable conclusions.** Every root-cause answer lists its evidence and the points each piece earned. Observed facts are kept separate from conclusions.
* **"I don't know" is a valid answer.** When the evidence conflicts, the incident is marked *uncertain* and goes to a human, rather than inventing a cause.
* **Every action is checked and recorded.** After an action, the system measures whether error rate and latency returned to normal. Every decision is written to an audit log.

# 3. Test environment

| Item | Value |
|---|---|
| Machine | Windows laptop, WSL2 Ubuntu: 8 CPUs, 8.7 GB RAM, 4 GB swap |
| Containers | Docker Engine 29 inside WSL, Docker Compose 2.40 |
| Kubernetes | minikube v1.37 (Docker driver, 4 CPUs, 4 GB) |
| Load | Traffic generator at 5 requests/s: a realistic mix of orders, product and user reads, and notifications |
| Run profile | "Full" profile (with Logstash). A lighter "lite" profile exists as a fallback but was not needed. |

Phases 1–3 were first developed on a VirtualBox VM. That VM kept freezing for 1–5 minutes at a time, because Windows' Hyper-V forced VirtualBox into a slow mode. Every Phase 4 and Phase 5 result in this report was therefore produced after moving to WSL2, where a freeze check found no stalls. All test runners also watch for host freezes. A run that overlaps one is marked *invalid* and repeated, never counted as a pass or a fail. In the final runs no run was invalid.

# 4. Phase 1 — The monitored application

## 4.1 What it is

Six services behind one gateway:

| Service | Port | Does |
|---|---|---|
| api-gateway | 3000 | Single entry point; forwards `/api/users`, `/api/products`, `/api/orders`, `/api/payments`, `/api/notifications` |
| user-service | 3001 | Register and fetch users |
| product-service | 3002 | Catalogue, product details, stock checks |
| payment-service | 3003 | Simulated payment provider (the main target for fault injection) |
| notification-service | 3004 | Records order and payment notifications |
| order-service | 3005 | Creates orders: checks the user and product, charges the payment, then sends a notification (best effort) |

## 4.2 Changes made for the later phases

Phase 3–5 needed better telemetry, so the Phase 1 and 2 code was improved first:

* **One logger for all services.** Every log line carries service, version, pod, platform, event type and request ID. 5xx responses are logged as `error` and 4xx as `warn`.
* **Error classification.** The categories are `internal_error`, `db_connection_error`, `downstream_error`, `downstream_timeout` and `downstream_unreachable`, so a service's own errors can be told apart from errors it received from a dependency.
* **Runtime fault injection.** `PUT /admin/faults` with `error_rate`, `latency_ms`, `cpu_burn_ms`, `db_failure` and `unready`. It is enabled only in test environments, and every fault is off at start.
* **Readiness that means something.** `/ready` checks the database. `/version` reports the build version. A `service_started` event marks every deployment.
* **Correct failure semantics.** The order service now returns 502 or 504 when payment fails, instead of a misleading 409.
* **A genuinely faulty release.** Payment images `2.0.0-faulty` and `2.1.0-faulty` are built with a code defect. Only a rollback fixes them.
* **Fixes.** The database script now creates all five tables, and a stale duplicate file was removed.

## 4.3 Verification

* The complete order workflow works through the gateway (user → product → order → payment → notification). On Kubernetes, the scripted smoke test (create user, create product, place order → HTTP 201) passed on 12 Dec 2026.
* All fault switches were used repeatedly in Phases 3–5 (more than 100 injected faults in total) and behaved the same every time.

# 5. Phase 2 — Centralized logging and metrics

## 5.1 What it is

* Services write JSON logs to standard output. **Filebeat** collects them from Docker (Compose) or from every Kubernetes node (a DaemonSet). **Logstash** parses and enriches them into the daily index `aiops-logs-v2-YYYY.MM.DD`. **Kibana** has data views for logs, anomalies, incidents and the remediation audit.
* **Prometheus** scrapes every service every 5 s.

## 5.2 Problems found and fixed

| Problem | Effect | Fix |
|---|---|---|
| Elasticsearch's and Kibana's own logs mapped `app.service` as an object | **Application logs were being rejected** by Elasticsearch | Logstash puts only application JSON under `app.*` (infrastructure logs go under `infra`); new index with an explicit template |
| Filebeat batching | Logs arrived 8–47 s late, too slow for 15 s windows | Queue and backoff tuning: **1–2 s delay** |
| Prometheus scrape interval | Too few samples per 15 s window | 5 s scrape for the application services |

## 5.3 Verification

* Log delay (log line written → searchable) measured at **1–2 s**, also in the lite profile (1.1–1.9 s).
* One request can be followed across services by its request ID. The RCA uses exactly this to rebuild call chains.

# 6. Phase 3 — Anomaly detection

## 6.1 Method

Every 15 seconds, waiting 8 s so that late logs arrive, the engine computes about 30 **features** per service:

* request rate, 4xx and 5xx rates, and error and warning counts
* latency p50, p95, p99 and mean
* timeouts, downstream errors and database errors
* new log templates, versions seen and per-pod statistics
* CPU and memory from Prometheus

Six **detectors** vote on each feature: rolling z-score, MAD, EWMA, rate of change, absolute thresholds and Isolation Forest. **Noise controls** stop small blips from becoming alerts:

* a feature needs a minimum number of requests or events before it can vote
* the change must also be practically large, e.g. +250 ms p95 or +8 % 5xx rate
* at least 2 detectors must agree, or a hard threshold must fire
* anomalous windows are kept out of the baseline
* severity rises with consecutive anomalous windows

## 6.2 Test method

The labelled run `phase3-main` used 5 req/s of traffic and an 8.5-minute warm-up. Each fault was injected for 75 s, followed by 105 s of recovery. The fault types were:

| Fault | Injection |
|---|---|
| payment HTTP 500 | payment-service `error_rate=0.5` |
| payment latency | payment-service `latency_ms=1500` |
| product DB failure | product-service `db_failure=true` |

Measured:
* **Recall**: the fault was detected on the faulty service.
* **Delay**: from fault start to the anomaly being emitted.
* **Precision**: the fraction of anomalous windows that fall within a fault period.
* **False positives per hour**: firings outside fault periods.

The table uses the final detector configuration, replayed on the recorded windows.

## 6.3 Results

| Fault | Detected | Median delay |
|---|---|---|
| payment HTTP 500 | **5/5** | 12 s |
| payment latency | **5/5** | 20 s |
| product DB failure | **4/4** | 16 s |
| **All** | **14/14 (recall 1.0)** | — |

Per detector:

| Detector | Recall | Precision | False positives / hour |
|---|---|---|---|
| z-score | 0.86 | 0.95 | 36 |
| MAD | 1.00 | 0.94 | 46 |
| EWMA | 0.86 | 0.95 | 36 |
| Rate of change | 0.86 | 0.90 | 30 |
| Threshold | 1.00 | 0.97 | 15 |
| Isolation Forest | 0.36 | 0.89 | 55 |
| **Ensemble (used)** | **1.00** | **0.95** | **36** |

**Reading the table.** No single statistical detector finds everything. For example, z-score, EWMA and rate of change each miss 2 of the 5 latency faults. The ensemble finds all 14. Isolation Forest is weak on its own here. The likely reason is its short training history: it needs 30 normal windows, and the warm-up gave it only about 34. It is kept as a supporting voter, not a decision maker.

## 6.4 Limitations of the Phase 3 numbers

* **They come from the old VM.** This run was made on 8 Dec 2026 on the VirtualBox VM, before the move to WSL2. That VM froze repeatedly. The services really did stall during those freezes, so the detector was right to flag them. They count as "false positives" only because no fault was injected at the time. The false-positive rate of 36 per hour is therefore pessimistic and is **not** a measure of detector noise on a healthy machine.
* **The false-positive rate is extrapolated.** Only 0.33 hours of healthy time were scored.
* **Product DB failure had 4 injections, not 5,** in this run.
* **They were not re-run on WSL2.** The later Phase 4 and 5 runs, which were made on WSL2, use the same detectors. There, every injected fault was detected (30/30 and 15/15), and every incident could be matched to an injected fault.

# 7. Phase 4 — Probable root cause analysis

## 7.1 Method

1. **Grouping.** Anomalies within 120 s of each other on related services (according to the dependency map) become one incident. Unrelated failures at the same time stay separate.
2. **Evidence.** Six kinds:
   * which service failed **first**
   * the **deepest failing service** in real call chains, rebuilt from request IDs
   * **own errors** compared with errors **passed on** from a dependency
   * a **recent deployment** of a new or known-bad version
   * **one bad pod** among healthy replicas
   * **CPU or memory** pressure
3. **Ranking.** Each candidate service earns points with a written reason. For example, earliest onset +30, origin of failing traces +30 × fraction, new release +20, only passed-on errors −20.
4. **Confidence** = min(1, top/80) × (1 − 0.5 × second/top). Below 0.5, or with no direct evidence, the answer is **uncertain**.
5. **Category and suggested action.** The categories are `bad_release`, `unhealthy_replica`, `resource_pressure`, `dependency_failure`, `latency_degradation`, `service_failure` and `unknown`.

## 7.2 Test scenarios

Each scenario ran 5 times, starting from a healthy system. Faults lasted 75 s, followed by 150 s of settling.

| Scenario | Injected | Correct answer |
|---|---|---|
| payment latency (timeouts) | payment `latency_ms=6000` (above order's 5 s timeout) | payment-service; order and gateway are only victims |
| notification only | notification `error_rate=0.9` | notification-service, and payment must **not** be blamed |
| two unrelated faults | user `error_rate=0.9` **and** notification `latency_ms=2500` at once | two separate incidents, each naming its own source (or one merged incident marked uncertain) |
| conflicting origins | order `error_rate=0.4` **and** payment `error_rate=0.6` | **uncertain**: two independent origins in one call chain |
| payment HTTP 500 | payment `error_rate=0.6` | payment-service |
| product DB failure | product `db_failure=true` | product-service, category dependency_failure |

**The scorer is strict.** A run passes only if:
* the expected source is named, or the incident is marked uncertain when that is the right answer;
* **no** incident during the run blames a service that had no fault;
* in the two-fault scenario, each service is the source of its **own** incident.

## 7.3 Results (run `phase4-rca-final`, WSL2, final code)

| Scenario | Passed | Probable source found | Category | Median confidence | Median fault → incident |
|---|---|---|---|---|---|
| payment latency | **5/5** | payment-service | latency_degradation | 0.88 | 15.1 s |
| notification only | **5/5** | notification-service | service_failure | 0.88 | 14.8 s |
| two unrelated faults | **5/5** | user-service **and** notification-service, separately | service_failure / latency_degradation | 0.69 | 14.8 s |
| conflicting origins | **5/5** | *uncertain* (correct) | unknown | 0.28 | 14.9 s |
| payment HTTP 500 | **5/5** | payment-service | service_failure | 0.69 | 14.8 s |
| product DB failure | **5/5** | product-service | dependency_failure | 0.69 | 14.8 s |
| **Total** | **30/30** | | | | |

The run produced 35 incidents: one per experiment, plus the second incident in each two-fault run. None were stray, and no run was invalid.

## 7.4 Defects found while testing, and fixed

Testing found real reasoning errors. Each was fixed and given a unit test that fails on the old code.

| # | Defect | Consequence | Fix |
|---|---|---|---|
| 1 | Onset times from logs (exact) were compared with onset times from 15 s windows (coarse) | A victim service could look "first" | Window-based onsets are ranked by the window's end |
| 2 | The "leaf service" bonus ignored failing dependencies named in the error messages | The wrong service could get the bonus in the notification-only case | The named failing targets are now considered |
| 3 | With two simultaneous failures, the gateway and order service joined the wrong incident | That incident then blamed user-service for notification's failure | When two incidents compete, prefer the one containing the dependency the errors name |
| 4 | Evidence belonging to the other active incident leaked into the analysis | Double blame | Services owned by a concurrent incident are excluded, and their requests are set aside |
| 5 | The first scorer was too lenient | It passed a wrong answer | Added the "no wrong blame" and "separate sources" checks |

# 8. Phase 5 — Automated remediation on Kubernetes

## 8.1 Setup

* **Namespaces.** `aegisops` holds the application: 6 Deployments (payment and order with 2 replicas each) and a PostgreSQL StatefulSet. `aiops-system` holds Prometheus, the Filebeat DaemonSet, the AIOps engine and the remediation engine.
* **Policy** (`services/remediation-engine/config/policy.yaml`):

| Rule | When | Action | Approval |
|---|---|---|---|
| rollback-bad-release | `bad_release`, confidence ≥ 0.75 | rollback | automatic |
| rollback-needs-approval | `bad_release`, confidence 0.5–0.75 | rollback | **human** |
| replace-unhealthy-replica | `unhealthy_replica`, ≥ 0.6 | delete the bad pod, then rollout restart | automatic |
| bounded-scale-up | `resource_pressure`, ≥ 0.5 | +1 replica, max 5 | automatic |
| default | anything else, or uncertain | escalate to a human | — |

* **Safety controls.**
  * 300 s cooldown per service
  * at most 2 attempts per incident, and never the same action twice
  * one action at a time
  * never delete the last ready pod
  * a kill switch and a dry-run mode
  * every decision is audited
* **Verification.**
  1. Wait for the rollout to become ready.
  2. Wait 30 s to stabilise.
  3. Measure 5xx rate and p95 latency from Prometheus. Healthy means 5xx ≤ max(5 %, 2 × baseline) and p95 ≤ max(1 s, 2 × baseline).
  4. Outcome: resolved, or failed (then escalate).

## 8.2 Least-privilege test

`scripts/k8s/verify-rbac.sh` asks Kubernetes what the remediation account may do (`kubectl auth can-i`):

| Check group | Checks | Result |
|---|---|---|
| Must be **allowed**: get/list/patch deployments, patch deployments/scale, list replicasets, list/delete pods, all in `aegisops` | 7 | 7 PASS |
| Must be **denied**: secrets, delete/create deployments, create pods, pod exec, configmaps, other namespaces, nodes, namespaces, cluster role bindings | 12 | 12 PASS |
| The AIOps engine has **no** service-account token | 1 | PASS |
| **Total** | **20** | **20/20** |

## 8.3 Scenarios

Each scenario starts from a verified healthy state, under 5 req/s of traffic, after an 8-minute warm-up.

| Scenario | What the test does | Pass criteria |
|---|---|---|
| faulty release | Deploys payment `2.0.0-faulty` | Source payment-service, category `bad_release`, rollback executed, verified, version 1.0.0 running and ready |
| unhealthy replica | Makes **one** of the two payment pods fail every request | Category `unhealthy_replica`, the right pod identified and deleted, 2 ready replicas again, resolved |
| resource pressure | CPU burn in payment | Category `resource_pressure`, scale-up within the 5-replica cap |
| unknown incident | Product database outage (no automatic fix exists) | Escalated with evidence, **no** action |
| failed remediation | Deploys `2.0.0-faulty` then `2.1.0-faulty`, so the rollback lands on another faulty version | One rollback, verification **fails**, **not** repeated, escalated |
| cooldown violation | A second replica failure soon after the first was fixed | First fixed; second escalated because of the cooldown, with **no** second action |

## 8.4 Results (final engine code)

| Scenario | Runs | Passed | Detected after | Recovery time (first failure → verified healthy) |
|---|---|---|---|---|
| faulty release | 5 | **5/5** | 26–40 s | 98–137 s |
| unhealthy replica | 2 | **2/2** | 19–25 s | 97–100 s |
| resource pressure | 2 | **2/2** | 22–40 s | 96–112 s |
| unknown incident | 2 | **2/2** | 19–21 s | escalated (correct) |
| failed remediation | 2 | **2/2** | 22–38 s | escalated after the failed check (correct) |
| cooldown violation | 2 | **2/2** | 26–52 s | escalated: "remediated 196 s / 135 s ago, cooldown 300 s" |
| **Total** | **15** | **15/15** | | |

Detail per faulty-release run: every run named payment-service with category `bad_release` at confidence 0.94, executed a rollback, verified it and resolved the incident (incidents INC-0020 … INC-0024).

The runs also produced two extra incidents, INC-0028 and INC-0030. These were recurrences of resource pressure inside the cooldown. They were correctly escalated instead of being scaled again.

## 8.5 Defects found by the first live pass, and fixed

The first pass on Kubernetes failed in 3 of 15 runs. The failures were real reasoning errors, not test noise:

| # | Defect | Consequence | Fix |
|---|---|---|---|
| 1 | "New version" meant "never seen in the last 6 h" | Re-deploying a faulty version that had been seen before was **not** treated as a release (2 of the first 5 faulty-release runs failed) | Compare with the version running just before the rollout |
| 2 | A deployment up to 60 s **after** the problem started was accepted as its cause | Wrong blame | Only deployments up to 10 s after onset count (pods announce themselves slightly before serving) |
| 3 | Restoring a known-good version was blamed as a bad release | The engine could have rolled back **to the faulty version** | Each version's track record is checked in the logs (≥ 200 requests and ≤ 10 % errors before the change means a restore, not a suspect). One bad pod with a healthy twin on the same version means a replica problem, not a release |
| 4 | An escalated incident stopped collecting its continuing symptoms | A fresh incident opened that automation could act on again | Escalated incidents keep absorbing related anomalies |
| 5 | The cluster used a 120 s "demo" cooldown, shorter than one detect → fix → detect cycle (135–196 s) | A cooldown violation could never occur | Restored the policy default of 300 s. This was a configuration change, not a code change |

After the fixes all 15 runs passed. Replaying the Phase 4 data through the new code still gives 30/30.

# 9. Unit tests

| Suite | Tests | Covers |
|---|---|---|
| AIOps engine (`services/anomaly-detection/tests`) | **27** | Detectors fire only on spikes; spread floor and minimum-count noise controls; baseline protection; dependency graph; incident grouping and separation; payment 500 and latency attribution; bad release → rollback; uncertain on conflicting origins; replica-specific failure; shared-cause handling; concurrent incidents; all release and restore cases from section 8.5; escalated incidents; freeze guard |
| Remediation engine (`services/remediation-engine/tests`) | **16** | Policy matching; non-allowlisted action rejected; successful rollback resolves; failed rollback not repeated and escalated; action limit; unknown incident escalated; kill switch and dry run; cooldown; approval flow; never delete the last ready pod; bounded scale-up; verification (resolved, failed, rollout not ready, waits for traffic) |

Both suites pass in the project's virtual environments and in clean containers. They were re-run on 12 Dec 2026.

# 10. How the phases meet the plan's completion gates

| Plan gate | Evidence |
|---|---|
| Phase 1: order workflow works; failure scenarios repeatable | Smoke test; more than 100 repeatable injections |
| Phase 2: trace one request's logs centrally | Request-ID correlation used by the RCA; 1–2 s log delay |
| Phase 3: a repeatable failure detected automatically with useful supporting data | 14/14; anomaly events include contributing features, baseline, observed value, event types and per-pod data |
| Phase 4: a multi-service failure correlated into one incident with a defensible source | 30/30; payment failures group the gateway, order and payment into one incident blaming payment, with evidence; conflicting evidence → uncertain |
| Phase 5: detect → investigate → remediate → verify, reliably | Faulty release 5/5 end to end; failure, cooldown and unknown cases escalate correctly |
| Phase 6: commit → Jenkins → Kubernetes | Not done yet; see the separate Phase 6 guide |

# 11. Limitations and honest notes

* **Small number of runs.** The faulty-release scenario ran 5 times and the other five Phase 5 scenarios ran 2 times each. That is enough to show they work, but not enough to claim a failure rate.
* **One machine.** Everything ran on one laptop. Timings (detection 15–50 s, recovery about 100–140 s) depend on the 15 s window and the 30 s stabilisation wait, and would be similar elsewhere. Load-related numbers would not.
* **Phase 3 numbers come from the old VM** (section 6.4).
* **Faults are injected, not natural.** The scenarios are realistic, but the system has not seen real-world incidents.
* **Different cooldown setting.** All Phase 5 scenarios except cooldown ran with the old 120 s cooldown setting. This does not affect them, because the test runner waits for the cooldown to expire before every experiment.
* **No automatic fix for dependency failures** such as a database outage. By design, these are escalated to a human with the evidence attached.

# 12. How to run it

Short version. The full instructions are in `docs/PHASES_3_4_5.md`, section 7.

```bash
# Compose (Phases 1-4)
docker compose -f docker-compose.yml up -d --build
docker compose -f docker-compose.logging.yml up -d
docker compose -f docker-compose.monitoring.yml up -d
scripts/setup-elasticsearch.sh
docker compose -f docker-compose.aiops.yml up -d --build          # dashboard: http://localhost:8000
python3 scripts/traffic_generator.py --rps 5 --duration 900 &
python3 scripts/fault-injection/fault.py set payment-service error_rate=0.6
python3 scripts/fault-injection/fault.py clear all

# Tests and evaluations
cd services/anomaly-detection && venv/bin/python -m pytest -q tests
venv/bin/python evaluation/run_rca_scenarios.py --reps 5 --run-dir evaluation/runs/<name>
venv/bin/python evaluation/evaluate_rca.py evaluation/runs/<name>

# Kubernetes (Phase 5)
minikube start --driver=docker --cpus=4 --memory=4096
scripts/k8s/build-images.sh && scripts/k8s/deploy.sh && scripts/k8s/verify-rbac.sh
python3 scripts/k8s/run_scenarios.py faulty_release --reps 5
python3 scripts/k8s/run_scenarios.py unhealthy_replica resource_pressure unknown_incident failed_remediation cooldown_violation
```

| Evidence | Location |
|---|---|
| Phase 3 report | `services/anomaly-detection/evaluation/runs/phase3-main/evaluation_replay.md` |
| Phase 4 report | `services/anomaly-detection/evaluation/runs/phase4-rca-final/rca_evaluation.md` |
| Phase 5 reports | `infrastructure/k8s/reports/phase5-final-faulty-release.md`, `phase5-final-others.md`, `phase5-final-cooldown.md` |
| Design document | `docs/PHASES_3_4_5.md` |
| Progress log | `docs/PROGRESS.md` |

<!-- AegisOps — How It Works -->

<div class="cover">
<div class="t1">AegisOps</div>
<div class="t2">How It Works<br/>A plain-language guide to every part of the project</div>
<div class="t3">From a single log line to an automatic rollback · December 2026</div>
<div class="box">
<b>How to read this guide.</b> Part A is the whole story in a few pages, with a hospital analogy and one real incident followed second by second.
Part B opens each box and explains what it does, how, and why it was built that way. It uses small worked examples with real numbers from the project.
Part C covers the testing machinery, the safety design, a glossary and a map of where everything lives in the code.
No previous knowledge of AIOps, statistics or Kubernetes is assumed.
</div>
</div>

<h1 class="first">Contents</h1>

[TOC]

# Part A — The big picture

## A.1 The idea in one sentence

AegisOps is an **automatic on-call engineer** for a small online shop. It notices when something goes wrong, works out what caused it, fixes it if the fix is safe and well understood, checks that the fix worked, and calls a human for everything else.

## A.2 The hospital analogy

| Hospital | AegisOps | What it is in the project |
|---|---|---|
| Patients | The six microservices of the shop | API gateway, user, product, order, payment, notification |
| Heart monitors and charts | **Logs** (what each service says it did) and **metrics** (numbers like CPU and request counts) | Filebeat → Logstash → Elasticsearch; Prometheus |
| A nurse checking the monitors every few minutes | **Anomaly detection**: every 15 s, compare each service with its own normal behaviour | AIOps engine, detectors |
| A doctor's diagnosis | **Root cause analysis (RCA)**: which patient is the real source, and why | AIOps engine, RCA module |
| A treatment protocol: "for condition X give medicine Y, never more than Z" | **Remediation policy**: for category X do action Y, with limits | `policy.yaml` |
| The treating doctor, who may only use approved medicines | **Remediation engine** with a restricted Kubernetes account | `remediation-engine` |
| A check-up after treatment | **Verification**: are errors and latency back to normal? | Prometheus queries |
| Calling the specialist | **Escalation** to a human when unsure or when treatment failed | Incident status `escalated`, notification |
| The patient file | **Incident record** and **audit log** | Elasticsearch indices, Kibana |

Two rules from medicine are built in:

* **The person reading the charts cannot give medicine.** The AIOps engine is read-only. Only the remediation engine can act, and only through a short allowlist.
* **"I don't know" is better than a wrong diagnosis.** When evidence conflicts, the system says *uncertain* and calls a human.

## A.3 The whole loop in one picture

```
 [1] traffic ──> shop (6 services) ──> [2] logs + metrics ──> [3] features every 15 s ──> [4] detectors vote
         ▲                                                                                       │
         │                                                                                    anomaly
         │                                                                                       ▼
 [8] verify: errors back to normal?                                  [5] group anomalies into one incident
         ▲                                                                                       │
         │                                                                                       ▼
 [7] act through Kubernetes <──────────────── [6] RCA: probable source + category + confidence
     (rollback / replace pod / scale up)             │
                                                     └──> uncertain, or no safe action ──> escalate to a human
```

## A.4 One real incident, second by second

This is incident **INC-0022** from the final Phase 5 test on 12 Dec 2026. The test deployed a deliberately broken payment release, `2.0.0-faulty`. All times are UTC.

| Time | What happened | Which part did it |
|---|---|---|
| 12:24:13 | The test runner tells Kubernetes to use image `payment-service:2.0.0-faulty` | Test runner |
| 12:24:19 | A new payment pod starts and logs `service_started`, version 2.0.0-faulty, previous 1.0.0 | Kubernetes, service logger |
| 12:24:24.149 | **First failure**: the new pod throws an error (a "currency bug") for a payment. 3 ms later the order service and the gateway also log errors for the same request | Application |
| 12:24:15–12:24:30 | That 15 s window closes. The engine waits 8 s for late logs, then computes the features. On payment's new pods the 5xx rate jumped from 0 to more than 50 % (the old pod, still on 1.0.0, stayed at 0) | Feature pipeline |
| 12:24:38 | Several detectors agree, so the first **anomalies** are raised and **incident INC-0022** opens. That is 25.7 s after the bad deploy. By the next window, payment, order and gateway are all in it | Detectors, incident manager |
| 12:24:38–12:25:25 | **RCA** collects evidence and settles: payment-service, `bad_release`, confidence **0.94** | RCA |
| 12:25:25.47 | The remediation engine sees the finished RCA, matches rule `rollback-bad-release` (confidence ≥ 0.75), passes the cooldown and other safety checks, and **rolls back** payment from revision 26 (2.0.0-faulty) to revision 25 (1.0.0) | Remediation engine |
| 12:25:25–12:26:09 | **Verification**: the rollout becomes ready, it waits 30 s, then measures over 30 s. Payment: 0 % errors, p95 96 ms. Order: 0 %, 96 ms. Gateway: 0 %, 92 ms. All below the limits (5 % errors, 1000 ms p95) | Verifier |
| 12:26:09.6 | The incident is **resolved**. Recovery time from the first failure to verified recovery: **105.5 s** | Incident manager |

The RCA explained its answer like this. This is the real output:

```
payment-service   score 75
  earliest onset (tied) at 12:24:24.149Z                                      (+15)
  failure originates here in 59/59 traced requests                            (+30)
  version 2.0.0-faulty deployed at 12:24:13 (previous 1.0.0), 10.7s before onset (+20)
  no failing downstream dependency                                            (+10)
order-service     score -5
  earliest onset (tied) at 12:24:24.152Z (+15); errors are secondary (propagated) (-20)
api-gateway       score -5
  earliest onset (tied) at 12:24:24.153Z (+15); errors are secondary (propagated) (-20)

confidence = min(1, 75/80) x (1 - 0.5 x 0/75) = 0.9375 -> 0.94      category: bad_release -> rollback
```

The rest of this guide explains each line of that story.

# Part B — Each part in detail

## B.1 The shop: six services and a database

### What each service does

```
                     ┌──────────────> user-service (3001)  ── users table
                     │
 client ─> api-gateway (3000) ─> product-service (3002)    ── products table
                     │
                     ├──────────────> order-service (3005) ─┬─> user-service      (does the user exist?)
                     │                                      ├─> product-service   (price, stock)
                     │                                      ├─> payment-service   (charge)  ── payments table
                     │                                      └─> notification-service (best effort) ── notifications
                     └─> payment-service, notification-service (direct reads)
                                              all share one PostgreSQL server, each owns its own tables
```

When a customer places an order:

1. The gateway forwards `POST /api/orders` to the order service.
2. The order service asks the user service whether the user exists, and asks the product service for the price and stock.
3. It saves the order as *pending*.
4. It asks the payment service to charge. **Every call has a 5 s time limit.** If payment fails, the order answers 502. If payment does not answer in time, the order answers 504.
5. It records the payment result on the order, then asks the notification service to record a notification. This call is **best effort**: if notification fails, the order still succeeds.

This last point matters for the RCA. A failing notification service does not make orders fail. In the dependency map, that call is marked `propagates_failure: false`.

### How services help the monitoring (the shared observability module)

All six services use the same small module, `shared/observability/observability.js`. It gives every service the same "vital signs":

**A request ID.** The gateway gives each incoming request an ID, e.g. `098a84ea-…`, and every service passes it on in the `x-request-id` header. All log lines for one customer click therefore carry the same ID. This lets the RCA rebuild the path of a request through the services.

**Structured JSON logs.** Every line is machine-readable, with fixed fields. Here is a real line, shortened, from the order service on Kubernetes:

```json
{ "service": "order-service", "version": "1.0.0", "pod": "order-service-7597dbcd8-2mqls",
  "platform": "k8s", "namespace": "aegisops", "event_type": "http_request",
  "msg": "request completed", "responseTime": 65,
  "req": { "id": "098a84ea-976f-44ab-bfcd-27053a61f50f", "method": "POST", "url": "/orders" },
  "res": { "statusCode": 201 } }
```

**Error classification.** When something fails, the log says *what kind* of failure:

| event_type | Meaning | Whose fault? |
|---|---|---|
| `internal_error` | This service itself crashed or threw an error | **Its own** |
| `db_connection_error` | This service could not reach its database | Its database |
| `downstream_error` | A service I called answered with an error | **Someone else's** (named in the log) |
| `downstream_timeout` | A service I called did not answer in time | Someone else's |
| `downstream_unreachable` | A service I called could not be reached | Someone else's |

This one field is the difference between "payment is broken" and "order is broken *because* payment is broken".

**Health endpoints.** `/health` answers "I am alive". `/ready` answers "I can serve traffic" and checks the database. `/version` says which build is running. Kubernetes uses `/health` and `/ready` to decide whether to restart a pod or send it traffic.

**A startup announcement.** Each process logs `service_started` with its version. That gives the RCA a deployment history straight from the logs, so it never needs to ask Kubernetes.

### Fault switches (only for testing)

To test the platform you must be able to break the shop on purpose, repeatably. Each service has a protected endpoint `PUT /admin/faults`. It is switched on only when `FAULT_ADMIN_ENABLED=true`, and every fault is off at start.

| Fault | Effect |
|---|---|
| `error_rate=0.6` | 60 % of requests fail with HTTP 500 |
| `latency_ms=6000` | Every request is delayed by 6 s |
| `db_failure=true` | Every database call fails, as if the database were down |
| `cpu_burn_ms=300` | Each request burns 300 ms of CPU, which causes resource pressure |
| `unready=true` | `/ready` fails, so Kubernetes stops sending traffic to that pod |

There is also a **real faulty release**. The payment images `2.0.0-faulty` and `2.1.0-faulty` are built with `RELEASE_DEFECT=currency_bug`. About 60 % of payments then crash on a coding mistake (reading `.currency` of `undefined`). This is not a switch: only replacing the image, i.e. a rollback, cures it, just like a real bad release.

## B.2 Logs: from a service to Elasticsearch

```
 service ──stdout──> Docker / containerd log file ──> Filebeat ──> Logstash ──> Elasticsearch ──> Kibana
                                                    (collects)    (parses,      (stores,        (people
                                                                   enriches)     searches)       look)
```

1. A service writes a JSON line to its standard output. It does not know or care where the line goes.
2. The container runtime saves it in a log file on the machine.
3. **Filebeat** watches those files and ships new lines. Under Docker Compose there is one Filebeat container. On Kubernetes there is a Filebeat **DaemonSet**, meaning one copy on every node, and it adds the pod, namespace and container names.
4. **Logstash** parses the JSON. Application fields go under `app.*` (`app.service`, `app.version`, `app.res.statusCode`, …). Logs from infrastructure such as Elasticsearch itself go under `infra.*`, so the two cannot clash.
5. **Elasticsearch** stores everything in a daily index, `aiops-logs-v2-2026.12.12`. Its template fixes each field's type: a number stays a number, a name stays a keyword.
6. **Kibana** is the human window onto the logs: search, filter by service, version or status code, dashboards.

**Two problems had to be solved on the way:**
* Elasticsearch's own logs also had a field called `app.service`, but as an object rather than a word. Elasticsearch then **rejected** the shop's logs as having the wrong type. Moving infrastructure logs under `infra.*` fixed it.
* Filebeat sent logs in large, slow batches, 8–47 s late. A detector working in 15 s windows would see half-empty windows. After tuning, logs are searchable **1–2 s** after they are written.

## B.3 Metrics: Prometheus

Logs describe events. Metrics are numbers sampled over time. **Prometheus** asks every service for its `/metrics` page every 5 s and stores counters such as total requests, total 5xx responses, the request-duration histogram, CPU seconds used and memory in use. On Kubernetes it finds pods automatically and labels each number with the pod and version.

Prometheus is used twice:
* the detector reads **CPU and memory**, which logs do not contain, and cross-checks request counts;
* the verifier measures **error rate and p95 latency** after a fix.

## B.4 Turning raw data into features (every 15 seconds)

Detectors cannot look at thousands of log lines directly. The **feature pipeline** (`app/processing/`) summarises each service, for each 15-second window, into a few dozen numbers called **features**.

**Why 15 s?** It is short enough to notice a problem within about half a minute, and long enough to contain dozens of requests at normal traffic (5 req/s).

**Why wait 8 s?** A log line can arrive a second or two late, and the window must be complete before it is judged. So the window 12:24:15–12:24:30 is computed at about 12:24:38.

| Group | Features (per service, per window) | Illustrative example (healthy → faulty payment) |
|---|---|---|
| Traffic | request count, requests per second | 45 → 45 |
| Errors | 5xx count and rate, 4xx rate, error-log count, warning count | 5xx rate 0.00 → 0.57 |
| Speed | latency p50, p95, p99, mean | p95 95 ms → 110 ms |
| Failure types | timeouts, downstream errors (with the target named), DB errors | `internal_error` 0 → 26 |
| Change | versions seen, new log templates (lines never seen before) | new template "Cannot read properties of undefined" |
| Per pod | requests and 5xx rate for each pod | pod A 0.0, pod B 0.57 |
| Resources (Prometheus) | CPU cores, memory MB | 0.05 → 0.05 |
| History | value one and two windows ago, rate of change | — |

**New log templates.** The *template miner* replaces the changing parts of a message (numbers, IDs) with placeholders, so `"order 812 failed"` and `"order 913 failed"` count as the same template. A brand-new template appearing is a useful sign that new code is running, or new failures are happening.

## B.5 The detectors: is this window unusual?

Each feature of each service has its own **baseline**: its own recent history (the last 80 windows, i.e. 20 minutes). A detector compares the current value with that baseline. Six different detectors look at it in six different ways.

### The six detectors, with tiny examples

Suppose payment's p95 latency over the last 20 minutes was about **100 ms**, give or take **10 ms**, and now it is **400 ms**.

| Detector | Question it asks | Example | Fires when |
|---|---|---|---|
| **Z-score** | How many standard deviations above the average is this? | (400 − 100) / 10 = **30** | above 3 |
| **MAD** (median absolute deviation) | The same, but with the median and a spread that one past outlier cannot distort | similar, about 20 | above 3.5 |
| **EWMA** (exponentially weighted moving average) | Is it outside a "control band" around a smoothly updated average, which gives recent windows more weight? | band about 100 ± 30 ms, 400 is far outside | outside the band |
| **Rate of change** | Did it jump unusually fast since the last window? | +300 ms in one window | jump above 4 × usual jumps |
| **Threshold** | Did it cross an absolute line that is always bad? | p95 1500 ms, or 5xx rate 20 %, or 3 timeouts, or 3 DB errors, or 0.8 CPU cores | crossed |
| **Isolation Forest** (machine learning) | Looking at all features *together*, is this window easy to "isolate" from normal windows? | an odd *combination*, e.g. normal error rate but strange latency mix plus new templates | anomaly score high |

**Why so many?** Each has blind spots:
* Z-score is fooled by past outliers; MAD is not.
* EWMA notices slow drifts.
* Rate of change notices sudden steps.
* Thresholds catch obvious disasters even before a baseline exists.
* Isolation Forest notices strange combinations that no single feature shows.

In the Phase 3 test, z-score, EWMA and rate of change each missed 2 of the 5 latency faults, but the combination found 14 of 14 faults.

### How Isolation Forest works (simply)

Imagine all past normal windows as points in a space with one axis per feature. The algorithm builds 150 random "trees". Each tree repeatedly picks a random feature and a random cut value, splitting the points into smaller groups. A normal point sits in a crowd and needs many cuts to be separated. An unusual point sits alone and is separated after a few cuts. Few cuts on average means anomalous.

The model is trained only on windows judged normal, needs at least 30 of them, and is retrained every 20 windows. When it fires, the engine reports which features were furthest from their normal median, so the result stays explainable.

### Noise controls: why it does not cry wolf

A detector that alarms on every blip is useless. Five rules keep the noise down:

1. **Minimum counts.** A rate needs at least 5 requests and a count at least 3 events. One error out of two requests is "50 %" but means nothing.
2. **Practical significance.** The value must also move by a meaningful absolute amount: at least +250 ms p95, +8 % 5xx rate or +0.15 CPU cores. A jump from 100 ms to 130 ms can be "5 standard deviations" on a very stable service, but no user notices it.
3. **Spread floor.** If a baseline is perfectly flat (always 0 errors), its standard deviation is 0 and any single error would be "infinitely" unusual. A minimum spread is assumed, e.g. 3 % for the 5xx rate.
4. **Agreement.** An anomaly needs **at least 2 detectors to agree**, or the threshold detector to fire.
5. **Clean baselines.** Windows judged anomalous are **not** added to the baseline. Otherwise a long outage would slowly become "the new normal" and the alarm would stop. If a changed level persists for 40 windows (10 minutes), it is accepted as the new normal.

### Severity

| Situation | Severity |
|---|---|
| 1–2 detectors agree | medium |
| 3 or more agree | high |
| …and the previous window was also anomalous | one level higher (up to critical) |

### The freeze guard

If the machine running the engine itself freezes (a paused VM, a long swap pause), then when it wakes up the windows look as if the whole shop stopped and then exploded. That is a problem with the observer, not the shop. The engine watches its own clock. Windows that overlap a freeze of more than 5 s, plus a 20 s grace period, are recorded but **not judged**, and are kept out of the baselines.

### The anomaly event

When a window is anomalous, the engine writes an **anomaly event** to `aiops-anomalies` in Elasticsearch. It contains:
* the service, the window and the detectors that fired;
* the score and the severity;
* the **contributing features**, each with its baseline and observed value;
* supporting data: event types, which dependency the errors name, per-pod numbers, versions and new templates.

The RCA reads all of this.

## B.6 Incidents: grouping symptoms that belong together

One broken payment service produces anomalies on payment, order *and* gateway. The **incident manager** (`app/rca/incident_manager.py`) makes sure the operator sees **one problem, not three alarms**.

**Rules:**

* The first anomaly opens an incident.
* A later anomaly joins an open incident if it is **within 120 s** of that incident's last event **and** its service is **related** to a service already in the incident, through the dependency map.
* **A victim cannot pull in strangers.** The gateway is related to every service. If the gateway's errors are already explained by a failing dependency in the incident, the gateway cannot connect two unrelated failures into one incident.
* **Two incidents at once.** If an anomaly could join either of two active incidents, it joins the one containing the dependency its errors actually name, e.g. `downstream_error → notification-service`. If that does not decide it, it joins the one sharing the most direct dependencies.
* **Escalated incidents keep collecting** their continuing symptoms. Otherwise a still-broken service would open a new incident, and automation might act on it again.
* **Shared cause.** If 3 or more independent services degrade at the same moment, that suggests a common problem underneath, such as the host or the network. It becomes one *shared-cause* incident, reported as uncertain.

**Life cycle:**

```
 open ──> investigating ──> mitigating ──> resolved
   │            │                │   ▲
   │            └──────┬─────────┘   │
   └───────────────────┴──> escalated ┘      (resolved: after a verified fix, or 8 quiet windows = 2 min)
```

## B.7 Root cause analysis: who started it?

The RCA (`app/rca/analyzer.py`) treats every service in the incident, plus any other service with at least 3 errors, as a **suspect**. It collects six kinds of evidence, gives points for each, and picks the suspect with the most points.

### The six kinds of evidence

**1 — Who failed first? (earliest onset).** The first symptom time of each service is taken from the logs, to the millisecond: its first 5xx, its first own error, or, for a slow request, the moment the request *became* slow. The earliest service gets **+30**. Services that start within 1 s of each other share it, getting **+15** each. That is why all three services in INC-0022 got +15: they failed within 4 ms of each other, because one request failed through all three.

**2 — Where do failing requests start? (trace origin).** For up to 60 failed requests, the RCA collects every log line with that request's ID and rebuilds the call chain, e.g. gateway → order → payment. The **deepest service that failed itself** is that request's origin. A service whose dependency timed out counts as a victim, not the origin. The points are **+30 × the fraction** of requests originating there. In INC-0022 payment was the origin of 59 of 59 requests: +30.

**3 — Own errors or passed-on errors?** If *all* of a service's errors are of the "someone else's fault" kind (`downstream_error`, `downstream_timeout`, …), it is a victim: **−20**. Order and gateway got this in INC-0022.

**4 — Was something just deployed? (deployment evidence).** From the `service_started` events the RCA finds the version that was running just before the problem, and any change shortly before it:

* A version change that started **before** the problem (at most 10 s after onset, because a pod announces itself slightly before it serves traffic), to a version that is **not known to be good**, is a **suspect release**: **+20**.
* *Known good* means: in the 6 hours before the change, that version served at least 200 requests with at most 10 % server errors. A change back to such a version is a **restore**, not a release. It must never be blamed, or the system might "roll back" *to* the broken version.
* A restart without a version change scores only +5.

**5 — Is one replica sick? (replica comparison).** Payment and order run 2 copies (pods). If one pod has a high 5xx rate while its twin on the **same version** is healthy, the problem is that one pod, not the code: an `unhealthy_replica`.

**6 — Is it out of resources?** If CPU or memory clearly rose, that is evidence of **resource pressure**: **+10**.

There is also a **leaf bonus**. A suspect whose own dependencies are all healthy, so that nothing below it can explain its failure, gets **+10**.

### Confidence and the "uncertain" answer

```
confidence = min(1, top_score / 80) × (1 − 0.5 × second_score / top_score)
```

* The first part asks whether there is **enough** evidence. 80 points or more counts as full.
* The second part asks whether the winner is **clearly ahead**. If the runner-up is close, confidence drops.

**Worked example (conflicting origins test).** Order fails 40 % and payment fails 60 % at the same moment. Both are origins of failing requests. Suppose order scores 45 and payment 50. Then confidence = (50/80) × (1 − 0.5 × 45/50) = 0.625 × 0.55 = **0.34**, which is below 0.5, so the answer is **uncertain**. No service is blamed, and the suggested action is "investigate". The real test runs had a median confidence of 0.28 and were all reported uncertain, which is correct.

The answer is also uncertain if the top suspect has no **direct** evidence: no own errors, no trace origin, no release and no resource pressure.

### Concurrent incidents

If another incident is active at the same time, its services are removed from this incident's suspects, and requests that started there are set aside as "explained by the other incident". Without this rule, one failure could be blamed twice.

### Category: what kind of problem is it?

| Category | When | Suggested action |
|---|---|---|
| `bad_release` | The winner has a suspect release, and it is not a one-pod problem with a healthy twin on the same version | **rollback** |
| `unhealthy_replica` | One pod failing, its twin healthy | **restart / replace that pod** |
| `resource_pressure` | Resource evidence leads | **scale up** |
| `dependency_failure` | Database errors | investigate (human) |
| `latency_degradation` | Slowness or timeouts | investigate |
| `service_failure` | Own errors, no release or replica explanation | investigate |
| `unknown` | Uncertain | investigate |

### The incident record

The result is stored in the incident:
* `probable_source`, `category`, `confidence` and `suggested_action_class`;
* a **timeline**;
* `confirmed_facts`, which are observations. In INC-0022, for example: *"payment-service: 59 HTTP 5xx, own errors {'internal_error': 59}"* and *"per-pod 5xx rates: old pod 0.0, new pods 0.57 and 0.52"*;
* `hypotheses`, which are the scored suspects with their reasons.

Facts and conclusions are deliberately separated, so a human can check the reasoning. When the RCA has settled (30 s after the incident opens), the flag `rca_ready` becomes true, and that is the remediation engine's signal.

## B.8 The remediation engine: deciding and acting safely

The remediation engine (`services/remediation-engine/`) is a separate program. Every 5 s it asks the AIOps engine's API for incidents. For each new incident with `rca_ready`, it goes through these steps.

### 1. Decide (policy)

The policy file is an ordered list of rules. The first match wins:

```yaml
- rollback-bad-release:            bad_release,       confidence ≥ 0.75 → rollback_deployment (automatic)
- rollback-…-needs-approval:       bad_release,       confidence ≥ 0.50 → rollback_deployment (human approves)
- replace-unhealthy-replica:       unhealthy_replica, confidence ≥ 0.60 → delete_pod, then rollout_restart
- bounded-scale-up:                resource_pressure, confidence ≥ 0.50 → scale_up (max 5 replicas)
- default: escalate                (everything else, including uncertain and dependency failures)
```

### 2. Check the safety rules

* **Allowlist.** Only the four implemented actions, and only on the six named Deployments.
* **Cooldown.** At most one action per service per **300 s**. If something breaks again sooner, the first fix was probably not the real fix, so a human should look. The incident is escalated.
* **Attempt limit.** Each action runs at most once per incident, with at most 2 attempts in total.
* **One action at a time**, across the whole system.
* **Never the last pod.** `delete_pod` refuses to delete the last ready copy.
* **Bounded scaling.** Between 1 and 5 replicas, one step at a time.
* **Kill switch and dry run.** An operator can turn automation off, or make it only *say* what it would do.

### 3. Act (through Kubernetes)

| Action | What it really does |
|---|---|
| `rollback_deployment` | A Deployment keeps its old versions as ReplicaSets, each with a revision number. The engine finds the newest older revision and copies its pod template back into the Deployment. This is what `kubectl rollout undo` does. Kubernetes then replaces the pods one by one. |
| `delete_pod` | Deletes the sick pod. The Deployment notices it has one copy too few and starts a fresh one. |
| `rollout_restart` | Replaces all pods of the Deployment one by one. |
| `scale_up` | Raises the replica count by one, up to 5. |

The engine uses the official Kubernetes Python client, never a shell. So no command can be "injected" into it.

### 4. Verify

1. Wait until the rollout is **ready** (at most 150 s).
2. Wait **30 s** for things to settle (two detection windows).
3. Measure each affected service over 30 s from Prometheus: error rate and p95 latency.
4. Compare with limits taken from the incident's own baseline:
   * error rate ≤ max(**5 %**, 2 × baseline);
   * p95 ≤ max(**1000 ms**, 2 × baseline);
   * at least 3 requests, otherwise there is not enough traffic to judge, so wait and measure again.
5. **Healthy**, so the incident is `resolved` and the recovery time is recorded. **Still unhealthy after 2 measurements**, so the outcome is `failed`: try the next allowed action, otherwise escalate.

In the *failed remediation* test, the rollback landed on another faulty version (`2.1.0-faulty` rolled back to `2.0.0-faulty`). Verification measured errors still above 5 %, so it was marked failed, the rollback was **not** retried, and the incident was escalated. This is exactly the plan's rule: "if recovery fails, stop repeated actions and escalate".

### 5. Escalate when needed

Escalation sets the incident to `escalated` with the full evidence and the reason (e.g. *"no remediation rule for category 'dependency_failure'"* or *"cooldown violation: payment-service was remediated 135 s ago"*). It sends an `INCIDENT_ESCALATION` message through the shop's own notification service and can call an external webhook.

### 6. Audit everything

Every decision, action, verification and escalation becomes an audit record in a JSONL file and in the `aiops-remediation-audit` index, visible in Kibana. For INC-0022 the audit shows three records:
* `decision:execute` (matched rule rollback-bad-release, confidence 0.938);
* `action_executed` (payment-service revision 26 → 25, image 2.0.0-faulty → 1.0.0);
* `verification` (outcome resolved, with every measurement).

### Human approval

For medium-confidence releases the engine creates an **approval request** instead of acting. A person approves or rejects it through the API: `POST /approvals/<id>/approve`. Requests not answered within 15 minutes expire and are escalated.

## B.9 Kubernetes, just enough to follow the project

| Term | Meaning here |
|---|---|
| **Cluster / minikube** | Kubernetes is a system that runs containers and keeps them running. minikube is a one-machine Kubernetes for development; here it runs inside Docker on WSL. |
| **Namespace** | A folder for resources. `aegisops` holds the shop. `aiops-system` holds the monitoring and automation. |
| **Pod** | One running copy of a service (one container here). |
| **Deployment** | "Keep N pods of this image running." It replaces crashed pods and performs rolling updates. |
| **ReplicaSet / revision** | Each version of a Deployment's pod template. Old ones are kept (up to 10), which makes rollback possible. |
| **Service / NodePort** | A stable name and address in front of the pods, e.g. `payment-service:3003`. NodePort opens it on the minikube IP, e.g. gateway `:30080`, AIOps dashboard `:30800`. |
| **ConfigMap / Secret** | Settings and passwords given to pods. Each service also has a `<service>-faults` ConfigMap, used for the CPU-burn test. |
| **Liveness / readiness probe** | Kubernetes calls `/health` (and restarts the pod if it is dead) and `/ready` (and stops sending traffic while it is not ready). |
| **StatefulSet + PVC** | How PostgreSQL runs with storage that survives restarts. |
| **DaemonSet** | One pod per node, used for Filebeat. |
| **ServiceAccount + Role + RoleBinding (RBAC)** | An identity for a program, and the exact list of things it may do. |

**The remediation engine's permissions** (`infrastructure/k8s/aiops/40-remediation-rbac.yaml`) are only these, and only in `aegisops`:
* get, list and patch Deployments;
* get and patch their scale;
* get and list ReplicaSets;
* get, list and delete pods.

It cannot read secrets, open a shell in a pod (exec), create anything, or touch any other namespace. `scripts/k8s/verify-rbac.sh` asks Kubernetes about 19 operations (7 must be allowed, 12 must be denied) and checks that the AIOps engine has no token at all: 20/20 pass. The AIOps engine runs with `automountServiceAccountToken: false`, so even if someone broke into it, it would hold no key to the cluster.

**Where things run in Phase 5:**

```
 WSL2 Ubuntu (host)                            minikube (Kubernetes, 192.168.49.2)
 ┌─────────────────────┐                       ┌──────────────────────────────────────────────────────┐
 │ Elasticsearch :9200 │ <----- queries ------ │ aiops-system: aiops-engine (no token)                │
 │ Logstash :5044      │ <------- logs ------- │              remediation-engine (restricted account) │
 │ Kibana :5601        │                       │              prometheus, filebeat (DaemonSet)        │
 │ (Docker Compose)    │                       │ aegisops:     6 services + postgres                  │
 └─────────────────────┘                       └──────────────────────────────────────────────────────┘
```

Inside the cluster, the host is reachable as `host.minikube.internal`.

# Part C — Testing, safety, reference

## C.1 How the project was tested

| Tool | What it does |
|---|---|
| `scripts/traffic_generator.py` | A fake crowd of customers: 5 requests/s of orders, product and user reads, notifications, and a few bad URLs (normal 404s) |
| `scripts/fault-injection/fault.py` | Turns fault switches on and off: `set payment-service error_rate=0.6`, `clear all` |
| `evaluation/run_detection_eval.py` | Phase 3: warm-up, then repeated labelled fault injections. Writes `labels.json` and the recorded windows |
| `evaluation/evaluate_detection.py` | Scores recall, delay, precision and false positives per detector. `--replay` re-runs the detectors on the recorded windows with the current settings |
| `evaluation/run_rca_scenarios.py` | Phase 4: the 6 RCA scenarios, each from a healthy start, repeated |
| `evaluation/evaluate_rca.py` | The strict scorer: right source, or uncertain when that is expected; **no wrong blame**; separate incidents for separate faults |
| `evaluation/replay_incidents.py` | Re-runs detection, grouping and RCA on recorded logs. This shows whether a code change breaks earlier results without re-running the hour-long experiment |
| `scripts/k8s/run_scenarios.py` | Phase 5: the 6 Kubernetes scenarios with pass/fail checks and a report |
| `scripts/stall_monitor.py` + freeze checks | Detect host freezes. A run that overlaps one is invalid and repeated, never counted |
| `pytest` suites | 27 tests for the AIOps engine, 16 for the remediation engine |

**Why replay matters.** Every bug fix in Phase 5 changed the RCA. Instead of trusting that Phase 4 still worked, the recorded Phase 4 data was replayed through the new code, and it still gave 30/30.

**Why a strict scorer matters.** The first Phase 4 scorer only checked "was the expected service blamed somewhere?" It passed a run where a *different* incident wrongly blamed user-service. The final scorer fails any run in which an innocent service is blamed.

## C.2 What can go wrong, and what stops it

| Risk | Protection |
|---|---|
| The detector is fooled and tries to "do" something | It cannot: no Kubernetes credentials, and no action code |
| Wrong diagnosis leads to a wrong action | Confidence thresholds; uncertain goes to a human; only 3 categories ever act |
| Rolling back *to* a broken version | Known-good track record check; deploys after the onset are not blamed |
| An action makes things worse | Verification; a failed result is not repeated, and is escalated |
| Endless loop of actions | Cooldown 300 s per service; at most 2 attempts; one action at a time; escalated incidents absorb repeats |
| Taking the service down completely | Never delete the last ready pod; rolling updates keep old pods until new ones are ready |
| Runaway scaling | Hard cap of 5 replicas, +1 per step |
| A bug in the engine | Kill switch and dry-run mode; everything audited |
| The remediation account is stolen | It can only touch Deployments and pods in `aegisops`: no secrets, no exec, no create |
| The machine itself freezes | Freeze guard in the engine; invalid test runs are repeated |

## C.3 Glossary

| Term | Meaning |
|---|---|
| AIOps | Using data analysis and automation for IT operations |
| Anomaly | A time window in which a service behaves unusually compared with its own normal |
| Baseline | A feature's normal level and spread, learned from recent history |
| Ensemble | Several detectors voting together |
| Feature | One number that summarises a service in one window, e.g. 5xx rate |
| Incident | A group of related anomalies that are probably one problem |
| Onset | The time of the first symptom |
| p95 latency | 95 % of requests were faster than this |
| Precision / recall | Of the alarms, how many were real / of the real faults, how many were found |
| RCA | Root cause analysis: which service started it, and why |
| Remediation | An automatic fix |
| Rollback | Going back to the previous version |
| MTTR | Time to recovery; here, from the first failure to verified recovery |
| Escalation | Handing the incident to a human, with evidence |
| 5xx / 4xx | Server errors (the service's fault) / client errors (bad request, not found) |
| Request ID / trace | An ID that follows one request through all services, and the path it took |

## C.4 Where everything lives

| Area | Path |
|---|---|
| Shared logging, faults, health (Node) | `shared/observability/observability.js` (copied into each service by `scripts/sync-shared.sh`) |
| The six services | `services/<name>/src/` |
| Compose files | `docker-compose.yml` (shop), `docker-compose.logging.yml` (ELK), `docker-compose.monitoring.yml` (Prometheus…), `docker-compose.aiops.yml` (engine) |
| Log pipeline config | `infrastructure/logging/` (Filebeat, Logstash, index templates) |
| AIOps engine | `services/anomaly-detection/app/`: `processing/` (features), `detectors/`, `rca/` (incidents + analyzer), `api/` (REST + dashboard), `stall_guard.py` |
| Engine settings | `services/anomaly-detection/config/aiops.yaml` (dependency map, detector settings, RCA weights) |
| Remediation engine | `services/remediation-engine/app/`: `policy.py`, `engine.py`, `actions.py`, `verifier.py`, `audit.py`; policy in `config/policy.yaml` |
| Kubernetes manifests | `infrastructure/k8s/` (`app/`, `aiops/`); scripts in `scripts/k8s/` |
| Experiments and reports | `services/anomaly-detection/evaluation/runs/`, `infrastructure/k8s/reports/` |
| Documents | `docs/PHASES_3_4_5.md` (design), `docs/PROGRESS.md` (progress log), the three PDFs |

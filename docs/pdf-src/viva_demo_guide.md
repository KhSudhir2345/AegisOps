<!-- AegisOps — Viva Demo Guide -->

<div class="cover">
<div class="t1">AegisOps</div>
<div class="t2">Viva Demonstration Guide<br/>What to prepare, what to say, what to show</div>
<div class="t3">A 20–25 minute live demo, with a backup plan and likely questions · December 2026</div>
<div class="box">
<b>The story of the demo.</b> "Here is a working online shop. Watch what happens when a bad release goes out.
Nobody touches the keyboard, yet the platform notices, works out which service and which release caused it, rolls it back and proves the shop is healthy again.
Then watch what it does when it does <i>not</i> know a safe fix: it stops and calls a human."<br/><br/>
Everything in this guide was rehearsed on the project machine with exactly these commands (section 9).
</div>
</div>

<h1 class="first">Contents</h1>

[TOC]

# 1. The demo at a glance

| # | Segment | Time | What the examiners see |
|---|---|---|---|
| 1 | The problem and the idea | 2 min | One diagram: detect → investigate → act → verify |
| 2 | The system running | 2 min | All pods running in two namespaces; the analysis side has no Kubernetes key |
| 3 | Normal workflow and observability | 3 min | A real order; its logs across three services in Kibana, joined by one request ID |
| 4 | **Live demo 1: bad release → automatic rollback** | 5 min | Incident, root cause with reasons, rollback, verification, "resolved" |
| 5 | **Live demo 2: database outage → escalation** | 3 min | Incident with evidence, **no** automatic action, handed to a human |
| 6 | Safety | 2 min | RBAC proof (20/20), cooldown, kill switch, audit log |
| 7 | Results | 2 min | The result tables from the project report |
| 8 | CI/CD (Phase 6) | 2 min | Pipeline (if done), or the plan for it |
| 9 | Limitations and future work | 1 min | Honest list |
| | **Total** | **≈ 22 min** + questions | |

**The golden rule:** start the live demos early, and **talk while the system works**. A detection takes about 20–40 s and a full rollback cycle 2–3 minutes. Segment 4 is built so that you explain the RCA *while* it happens.

# 2. The day before

* [ ] **Laptop:** charger connected, Windows power mode *Best performance*. Close other heavy programs (browsers with many tabs, IDE indexing). The demo needs about 7 GB of the 8.7 GB that WSL has.
* [ ] **Run the full setup once**, exactly as on the day (section 3). Make sure everything comes up.
* [ ] **Run one rehearsal** of demos 1 and 2 (sections 5.4 and 5.5).
* [ ] **Prepare the backup material** (section 7). Take screenshots of the dashboard incident view, the Kibana trace, the audit output, the RBAC output and the report tables. Put them in one folder. If the network or the laptop fails, you present from them.
* [ ] **Print or open** the three project PDFs. The *Project Report* has the tables for segment 7, and *How It Works* has the diagrams for segment 1.
* [ ] **Know your numbers** (section 6): 14/14, 30/30, 15/15, 20/20, 27 + 16 tests, detection 15–40 s, recovery about 100–140 s.

# 3. Start-up: 60 minutes before the viva

Open **four Ubuntu (WSL) terminals** and name them in your head: **T1 setup**, **T2 traffic**, **T3 demo commands**, **T4 watch**.

## 3.1 Start everything (T1)

```bash
cd ~/AegisOps
# 1. log pipeline + Kibana on the host
docker compose -f docker-compose.logging.yml up -d elasticsearch logstash filebeat kibana
# 2. Kubernetes with the shop and the AIOps platform
minikube start
kubectl get pods -A | grep -v kube-system          # every pod Running / 1/1 or 2/2
# 3. index templates + Kibana data views (needs Kibana up: wait ~1-2 min after step 1)
scripts/setup-elasticsearch.sh
```

<div class="note"><p><b>If you set up Ansible in Phase 6</b>, the single command <code>cd infrastructure/ansible && ansible-playbook -i inventory.ini site.yml --ask-become-pass</code> does all of this. The compose shop containers (<code>aiops-user-service</code> etc.) stay <b>stopped</b>: on the viva day the shop runs on Kubernetes.</p></div>

## 3.2 Health checks (T1)

```bash
IP=$(minikube ip); echo $IP                                  # usually 192.168.49.2
curl -s http://$IP:30080/health                              # gateway: "healthy"
scripts/ci/smoke_test.sh http://$IP:30080 2>/dev/null || \
  curl -s -o /dev/null -w "orders API: %{http_code}\n" http://$IP:30080/api/products
curl -s http://$IP:30801/control                             # {"auto_remediation": true, "dry_run": false}
kubectl -n aegisops get deploy payment-service -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
# must be aegisops/payment-service:1.0.0  (if not: see 3.4)
python3 scripts/fault-injection/fault.py show all --k8s     # every fault must be off ({})
```

## 3.3 Start traffic, then let the platform learn (T2)

```bash
cd ~/AegisOps
python3 scripts/traffic_generator.py --base-url http://$(minikube ip):30080 --rps 5 --duration 7200
```

Leave it running for the whole viva. **The demo needs at least 10 minutes of traffic before demo 1.** The detectors learn each service's normal behaviour from the last minutes: statistical detectors need 12 windows (3 min), Isolation Forest 30 windows (7.5 min). Start traffic **at least 15 minutes before** you present.

## 3.4 Open the browser tabs (Windows browser)

| Tab | URL | Used in |
|---|---|---|
| AIOps dashboard | `http://192.168.49.2:30800` | Demos 1, 2 |
| Kibana | `http://localhost:5601` → *Discover* | Segment 3 |
| Remediation audit | `http://192.168.49.2:30801/audit?limit=10` | Demos 1, 2 |
| Prometheus (optional) | `http://192.168.49.2:30090` | Questions |
| The three PDFs | `docs/` | Segments 1, 7 |

If the Windows browser cannot open `192.168.49.2` (it is inside WSL's network), forward the ports in **T1**:

```bash
kubectl -n aiops-system port-forward --address 0.0.0.0 svc/aiops-engine 8000:8000 &
kubectl -n aiops-system port-forward --address 0.0.0.0 svc/remediation-engine 8001:8001 &
```

Then use `http://localhost:8000` and `http://localhost:8001/audit?limit=10` instead.

**If payment-service is not on 1.0.0** (for example after CI deployed something, or a demo was interrupted), reset it and wait 5 minutes before demo 1:

```bash
kubectl -n aegisops patch deployment payment-service --type=json -p '[{"op":"replace","path":"/spec/template/spec/containers/0/image","value":"aegisops/payment-service:1.0.0"},{"op":"replace","path":"/spec/template/metadata/labels/version","value":"1.0.0"}]'
```

## 3.5 Watch window (T4)

A live one-line view of the newest incidents, refreshed every 5 s:

```bash
watch -n5 "curl -s http://$(minikube ip):30800/incidents | python3 -c \"import sys,json
for i in json.load(sys.stdin)[:4]: print(i['incident_id'], i['status'].ljust(13), str(i.get('probable_source')).ljust(22), str(i.get('category')).ljust(20), i.get('confidence'))\""
```

# 4. What to say: segments 1–3

## Segment 1 — The problem and the idea (2 min)

**Show:** the loop diagram (*How It Works*, A.3), or the architecture diagram (*Project Report*, 2.2).

**Say (in your own words):**

> "In a microservice system, one broken service makes several services fail, so the operator sees many alarms and has to work out which one started it, and then decide what to do. AegisOps automates that: it **detects** unusual behaviour from logs and metrics every 15 seconds, **groups** the symptoms into one incident, **finds the probable root cause with evidence**, and **fixes it only if the fix is safe and well understood**: rollback, replace a pod, or scale up. It then **verifies** the fix with real measurements. Anything uncertain goes to a human. The shop itself is just a test patient: six small Node.js services."

## Segment 2 — The system running (2 min)

**Do (T3):**

```bash
kubectl get pods -n aegisops
kubectl get pods -n aiops-system
```

**Say:**

> "The namespace `aegisops` is the shop: gateway, user, product, order, payment and notification, with PostgreSQL. Payment and order run two copies each. The namespace `aiops-system` is the platform: Prometheus, Filebeat on every node, the **AIOps engine** that detects and diagnoses, and the **remediation engine** that acts.
> An important design choice: the AIOps engine has **no Kubernetes credentials at all**. The part that reasons cannot change anything. Only the remediation engine can act, through a restricted account, and only with four allowlisted actions."

## Segment 3 — Normal workflow and observability (3 min)

**Do (T3):** place a real order through the gateway.

```bash
scripts/ci/smoke_test.sh http://$(minikube ip):30080
```

(If you have not done Phase 6 yet, the script does not exist. Use the `curl` lines from the Phase 6 guide, Step 2.2, or simply show the traffic generator running in T2.)

**Do (Kibana):**

1. *Discover* → data view **AegisOps application logs** → *Last 15 minutes*.
2. Show the field list on the left: `app.service`, `app.version`, `app.pod`, `app.event_type`, `app.res.statusCode`. Say: "every service logs structured JSON with the same fields."
3. Filter `app.service : "order-service" and app.req.method : "POST"`, open one line and copy its `app.req.id`.
4. Filter `app.req.id : "<that id>"`.

You now see the **same request** in the gateway, the order service, the user, product and payment services and the notification service.

**Say:**

> "Every request gets an ID at the gateway, and every service passes it on and logs it. That is the plan's Phase 2 completion gate: one request traced across services. The root cause analysis uses exactly this to rebuild call chains."

# 5. The live demos

## 5.1 Before you start demo 1

* Traffic has run for **at least 10 minutes** (T2).
* T4 shows no open incident.
* The dashboard tab is open.

## 5.2 Demo 1 — A bad release is rolled back automatically (5 min)

**Say first (10 s):**

> "I will now deploy payment-service version 2.0.0-faulty. It contains a real coding bug: about 60 % of payments crash. Nobody will touch anything after this command."

**Do (T3):**

```bash
kubectl -n aegisops patch deployment payment-service --type=json -p '[{"op":"replace","path":"/spec/template/spec/containers/0/image","value":"aegisops/payment-service:2.0.0-faulty"},{"op":"replace","path":"/spec/template/metadata/labels/version","value":"2.0.0-faulty"}]'
```

**While it happens, narrate. The order of events and the rehearsal timings:**

| After | What happens (T4 / dashboard) | What you say |
|---|---|---|
| 0–15 s | Kubernetes starts a new payment pod; errors begin | "Kubernetes does a rolling update. The new pod announces its version in the logs." |
| 30–40 s | **Incident opens**: payment, order and gateway in **one** incident | "Three services are failing, but it is one problem, so there is one incident. The detectors compared each service with its own last 20 minutes, and at least two detectors had to agree." |
| about 1 min | RCA ready: **payment-service · bad_release · 0.94** | Open the incident on the dashboard and read the reasons (below) |
| about 1.5 min | Status **mitigating**: rollback executed | "Rule *rollback-bad-release*: category bad_release with confidence above 0.75, cooldown OK, deployment allowlisted. It rolls back to the previous revision." |
| about 2 min | Status **resolved** | "It waited for the rollout, waited 30 seconds, then measured error rate and p95 latency from Prometheus. Below 5 % errors and 1 second p95, so it is resolved." |

**On the dashboard, read the hypotheses aloud. This is the strongest moment of the demo:**

> "payment-service scored 75: it failed first (+15, tied, because one request fails through all three services within milliseconds); it is the origin of all traced failing requests (+30); version 2.0.0-faulty was deployed about 10 s before the first error and it is not a known-good version (+20); and nothing below it is failing (+10). Order and gateway score −5: their errors are only *passed on* from payment (−20). Confidence 0.94. So the category is bad_release and the suggested action is rollback."

**Then prove it (T3):**

```bash
kubectl -n aegisops rollout history deployment/payment-service | tail -3      # a new revision = the rollback
kubectl -n aegisops get deploy payment-service -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'   # ...:1.0.0
curl -s "http://$(minikube ip):30801/audit?limit=3" | python3 -m json.tool | grep -E '"decision"|"outcome"|"to_image"|"reason"'
```

**Say:**

> "The audit log shows the decision, the action from 2.0.0-faulty to 1.0.0, and the verification with the actual measurements. The time from the first failure to verified recovery is recorded as MTTR: about two minutes in the tests."

## 5.3 Demo 2 — An unknown problem is escalated, not "fixed" (3 min)

**Say first:**

> "Now a problem that has no safe automatic fix: the product service loses its database. Restarting or rolling back would not help, so the right behaviour is to tell a human, with the evidence."

**Do (T3):**

```bash
python3 scripts/fault-injection/fault.py set product-service db_failure=true --k8s
```

**Watch T4.** After about 20–40 s an incident opens. After about 1–1.5 min its status becomes **escalated**: probable source **product-service**, category **dependency_failure**.

**Show the reason (T3):**

```bash
curl -s "http://$(minikube ip):30801/audit?limit=3" | python3 -m json.tool | grep -E '"decision"|"reason"'
#   "decision": "escalated",  "reason": "no remediation rule for category 'dependency_failure'"
```

**Say:**

> "It found the right service and the right kind of problem, database errors inside product-service, but the policy has no rule for that category, so it **did not act**. It escalated with the evidence and sent a notification. The plan asks exactly this: unknown failures are escalated, not automatically remediated."

**Then repair it yourself (T3), as the human operator:**

```bash
python3 scripts/fault-injection/fault.py clear product-service --k8s
```

## 5.4 Optional demo 3 — Cooldown (only if time allows)

Right after demo 1, payment-service is inside its **300 s cooldown**. Make one payment pod sick:

```bash
POD=$(kubectl -n aegisops get pods -l app=payment-service -o jsonpath='{.items[0].metadata.name}')
python3 scripts/fault-injection/fault.py set payment-service error_rate=1 --k8s --pod $POD
```

The incident is diagnosed as **unhealthy_replica** but **escalated**: *"cooldown violation: payment-service was remediated N s ago"*. Say: "Two problems on the same service within five minutes means the first fix may not have been the real fix, so a human should look instead of the machine acting again." Afterwards: `kubectl -n aegisops delete pod $POD` (the operator's fix).

If you run it **more than 5 minutes** after demo 1, the same commands instead show the **automatic replacement** of the sick pod (category unhealthy_replica → delete_pod → resolved).

## 5.5 Practising demos 1 and 2 without an audience

The automated runner does the same as demos 1 and 2, with pass/fail checks and a report:

```bash
python3 scripts/k8s/run_scenarios.py faulty_release unknown_incident --report-name rehearsal
cat infrastructure/k8s/reports/rehearsal.md
```

(It runs its own traffic and an 8-minute warm-up. **Stop the T2 traffic generator first.**)

# 6. Segments 6–9

## Segment 6 — Safety (2 min)

**Do (T3):**

```bash
scripts/k8s/verify-rbac.sh
```

The script prints 7 allowed checks, 12 denied checks and the check that the AIOps engine has no token: all PASS.

**Say:**

> "The remediation account may only get, patch and scale Deployments and delete pods, only in the shop's namespace. It cannot read secrets, exec into pods, create anything or touch other namespaces. On top of that there are: a 300-second cooldown per service; at most two attempts per incident, and never the same action twice; never deleting the last healthy pod; scaling capped at 5 replicas; human approval for medium-confidence rollbacks; a kill switch; and every decision in an audit log."

Kill switch, optionally live:

```bash
curl -s -XPOST http://$(minikube ip):30801/control -H 'Content-Type: application/json' -d '{"auto_remediation": false}'
curl -s -XPOST http://$(minikube ip):30801/control -H 'Content-Type: application/json' -d '{"auto_remediation": true}'
```

## Segment 7 — Results (2 min)

Show the *Project Report*, section 1 (summary) and the tables of sections 6.3, 7.3 and 8.4:

| What | Result |
|---|---|
| Detection (Phase 3) | 14/14 injected faults detected; median 12–20 s; precision 0.95 |
| Root cause (Phase 4) | 30/30 scenario runs correct, including "uncertain" where it must be, and separate incidents for separate faults |
| Self-healing (Phase 5) | 15/15 scenario runs; rollback recovery 98–137 s from the first failure |
| Least privilege | 20/20 RBAC checks |
| Unit tests | 27 (AIOps engine) + 16 (remediation engine), all passing |

**Say something about how it was tested, not just the numbers:**

> "Every experiment starts from a verified healthy state. The scorer is strict: it fails a run if *any* incident blames an innocent service. Testing found real bugs. For example, the engine would have rolled back *to* a faulty version after a restore. Each bug was fixed with a regression test, and the earlier results were replayed through the new code to make sure nothing broke."

## Segment 8 — CI/CD (2 min)

* **If Phase 6 is done:** show the Jenkins pipeline view of a green build: tests → build → push → deploy → smoke test. Show the Docker Hub tags (`<commit>-<build>`) and `kubectl rollout history` with the CI revision. Mention that failed tests block deployment, and that a failed smoke test triggers `rollout undo`.
* **If not yet:** show the *Phase 6 CI/CD Guide* (pipeline diagram, section "The pipeline at a glance"). Say what is already prepared: the tests, the smoke test, the Jenkins image, and the Ansible playbook checked on this machine.

## Segment 9 — Limitations and future work (1 min)

Being honest scores better than overselling:

* Faults are injected, not real-world incidents. The number of repetitions is small (2–5 per scenario).
* Everything runs on one laptop. Phase 3's numbers were measured on the earlier VirtualBox VM.
* Database outages are only escalated: by design there is no automatic fix.
* **Future work:**
  * canary releases (promote or roll back automatically);
  * a Kubernetes HPA for scaling;
  * OpenTelemetry tracing instead of log-based traces;
  * LLM-written incident summaries, grounded in the evidence and never allowed to act.

# 7. Backup plan: if something goes wrong live

| Problem during the viva | What to do |
|---|---|
| No incident after 90 s in demo 1 | Check T2 traffic is running. If the engine was restarted recently, it is still learning; show the recorded incident **INC-0022** instead: `curl -s http://$(minikube ip):30800/incidents/INC-0022 \| python3 -m json.tool \| less` |
| The incident is open but nothing happens for more than 3 min | `curl -s http://$(minikube ip):30801/control`: is `auto_remediation` true? Then show the audit; if a cooldown applies, explain it. That is the safety design working. |
| Dashboard does not load in the Windows browser | Use the port-forward from section 3.4, or show the incident JSON in the terminal |
| Kibana slow or not loading | Skip to the terminal: `curl -s 'localhost:9200/aiops-logs-v2-*/_search?q=app.req.id:"<id>"&size=10' \| python3 -m json.tool \| grep -E '"service"\|"msg"'` |
| minikube does not start | Present from screenshots and the reports in `infrastructure/k8s/reports/phase5-final-*.md`. The numbers in them are the official results anyway. |
| A second small incident appears during demo 1 (e.g. notification-service, latency_degradation, escalated) | Expected now and then on a busy laptop; see section 9 for how to explain it. It shows the safety design: low confidence, no action, human informed |
| Laptop very slow | Stop Kibana (`docker stop aiops-kibana`); everything else is needed |
| After demo 1 payment is still faulty (very unlikely) | Run the reset command from section 3.4. Explain that this is exactly the *failed remediation* scenario: the platform escalates instead of retrying. |

**Pre-recorded evidence to keep open in a folder:** dashboard screenshots of a resolved bad-release incident and an escalated one, the Kibana trace, the `verify-rbac.sh` output, the three report files `infrastructure/k8s/reports/phase5-final-*.md` and `services/anomaly-detection/evaluation/runs/phase4-rca-final/rca_evaluation.md`.

# 8. Likely viva questions, with short answers

**Q: What is AIOps, and what is "AI" in your project?**
Using data analysis to run IT operations. The AI parts are the statistical and machine-learning anomaly detection (an ensemble including Isolation Forest) and the evidence-based root cause ranking. The automation part is policy-driven remediation. The "intelligence" is deliberately explainable: every conclusion lists its evidence.

**Q: Why not use only Isolation Forest, or a deep learning model?**
Little training data and the need for explanations. The statistical detectors work after 3 minutes and explain themselves ("p95 is 30 standard deviations above normal"). Isolation Forest adds the ability to spot unusual *combinations*. In the test, no single detector found all faults, but the ensemble found 14/14.

**Q: How do you avoid false alarms?**
Five noise controls: minimum counts, a practical-significance gate (e.g. at least +250 ms p95), a spread floor, at least 2 detectors agreeing (or a hard threshold), and anomalous windows kept out of the baseline.

**Q: How does it know payment is the cause and not order?**
Six kinds of evidence: who failed first, where failing requests originate (rebuilt from request IDs), own errors versus passed-on errors, recent deployments, replica comparison and resources. Each earns points with a written reason. Order's errors are all `downstream_error → payment-service`, so it gets −20 as a victim.

**Q: What if the evidence is contradictory?**
Confidence drops (the formula penalises a close runner-up). Below 0.5 the incident is marked *uncertain*, no service is blamed, and it goes to a human. The *conflicting origins* test checks this: 5/5 uncertain, median confidence 0.28.

**Q: What is the confidence formula?**
min(1, top/80) × (1 − 0.5 × second/top). The first part asks whether there is enough evidence; the second whether the winner is clearly ahead.

**Q: How is a rollback done? Why not just `kubectl rollout undo`?**
It is the same operation: the Deployment's pod template is replaced with the previous ReplicaSet's template. It is done through the Kubernetes API client instead of a shell, so nothing can be injected, and the engine can check preconditions and record the exact revisions.

**Q: How do you know the fix worked?**
Verification: wait for the rollout to be ready, wait 30 s, then measure the 5xx rate and p95 from Prometheus for every affected service. Limits are max(5 %, 2 × baseline) and max(1 s, 2 × baseline). Only then is the incident resolved.

**Q: What if the rollback goes to another bad version?**
Verification fails; the same action is never repeated; the incident is escalated. Tested in the *failed remediation* scenario, 2/2.

**Q: Could the system cause an outage itself?**
Several limits prevent it: it never deletes the last ready pod; Kubernetes rolling updates keep old pods until new ones are ready; scaling is capped; one action runs at a time; and the cooldown and attempt limits prevent loops. The kill switch and dry-run mode stop automation entirely.

**Q: What is least privilege here?**
The remediation ServiceAccount has a namespaced Role allowing only get/list/patch on Deployments, patch on their scale, list on ReplicaSets and list/delete on pods. `verify-rbac.sh` proves 7 allowed and 12 denied operations. The analysis engine has no token.

**Q: Why a cooldown of 300 s?**
One detect → fix → detect cycle takes about 135–196 s. If a service breaks again within 5 minutes of a fix, the fix probably did not address the cause, and a human should look. (A 120 s value was tried first. It was shorter than one cycle, so the cooldown could never trigger. It was found in testing and corrected.)

**Q: What was the hardest bug?**
Good answers:
* The restore-versus-release problem. After a rollback, the old version starts again. An early version of the engine would call that a "new release" and could roll back *to* the faulty version. The fix checks each version's track record in the logs.
* The VM freezes, which made test runs invalid. This led to the freeze guard and to moving to WSL2.

**Q: How long does detection take, and why?**
15–40 s. A window is 15 s, plus an 8 s wait for late logs, plus sometimes a second window for confirmation. A shorter window would make the statistics noisier.

**Q: Why ELK and Prometheus, both?**
Logs say *what happened*: errors, which dependency failed, request IDs and versions. Metrics give continuous numbers: CPU, memory, request rates. Detection uses both. Verification uses Prometheus because it answers within seconds.

**Q: How is the dependency map used?**
It decides which anomalies belong to the same incident, which service is a "leaf", and whether a caller's failure can be explained by a callee. The order → notification call is marked best effort, because a notification failure does not fail an order.

**Q: How would this scale to a real system?**
The design carries over: per-service baselines, the same features from any JSON logs, and rules in configuration files. What would change is the volume (sampling of traces, more Elasticsearch capacity), real tracing (OpenTelemetry) and a larger policy reviewed by the operations team.

**Q: What does CI/CD add?**
Repeatable, tested, versioned deployments. The image tag `<commit>-<build>` appears in every log line, so the RCA's deployment evidence points to an exact commit. CI's smoke test and the AIOps rollback are two independent safety nets.

# 9. Rehearsal record

Rehearsed on 12 Dec 2026 (UTC) on the project laptop. The commands were exactly those in sections 3–5: traffic at 5 req/s and a 9-minute warm-up.

**Demo 1, faulty release:**

| Time | Event |
|---|---|
| 17:49:02 | `kubectl patch` to `2.0.0-faulty` |
| 17:49:41 | Incident **INC-0043** seen: payment-service · bad_release · 0.938. The watch polls every 10 s, so it opened between 30 and 39 s after the deploy |
| 17:50:24 | Rule `rollback-bad-release` matched; rollback executed (82 s after the deploy) |
| 17:51:04 | Verification: "rollout ready; error rate and latency back within baseline limits", so the incident is **resolved** (about **2 min** after the deploy). The image is back on `aegisops/payment-service:1.0.0` |

**Demo 2, database outage:**

| Time | Event |
|---|---|
| 17:52:38 | `db_failure=true` on product-service |
| 17:52:59 | Incident **INC-0045**: product-service · dependency_failure · 0.688 (about 20 s) |
| 17:53:42 | **Escalated**: "no remediation rule for category 'dependency_failure'". No action taken |
| | The fault was then cleared by the "operator" |

**Something to be ready for.** During demo 1 a second, small incident appeared: **INC-0044**, notification-service · latency_degradation · confidence 0.50. One notification request took more than 2 s while the payment rollout was busy on the laptop, at a moment when notification had very few requests. The platform took **no action** and **escalated** it, because there is no rule for latency problems and the confidence was at the minimum. If an examiner sees such an incident, explain it honestly:

> "That is a real but minor slowdown, measured from very few requests while the laptop was busy with the rollout. Notice what the system did: it reported it with its evidence, gave it the lowest confidence, and handed it to a human instead of acting. On a busier service this would not trigger. A minimum-request threshold per incident would be a sensible improvement."

It did not appear in the official Phase 4 and 5 test runs.

# 10. After the viva

```bash
# T2: Ctrl+C the traffic generator
python3 scripts/fault-injection/fault.py clear all --k8s        # make sure no fault is left on
minikube stop                                                   # keeps everything for next time
docker compose -f docker-compose.logging.yml stop               # ELK + Kibana
```

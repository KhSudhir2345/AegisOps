# AegisOps — progress report (8 Dec 2026)

Status of Phases 3, 4 and 5, how far testing got, and the exact steps to
resume. Design details are in `docs/PHASES_3_4_5.md`.

> **Update 9 Dec 2026: the project is moving from the VirtualBox VM to WSL2.**
> On Windows, Hyper-V stays on (systeminfo: "A hypervisor has been detected";
> `bcdedit /set hypervisorlaunchtype off` did not stick). VirtualBox therefore
> runs in its slow mode and freezes the VM for up to 5 minutes under test load.
> Phase 4 run `phase4-rca-2`: 9 of 10 runs invalid, the only clean run passed.
> New environment: WSL2 Ubuntu with Docker Engine inside WSL (not Docker
> Desktop). One-time setup: `bash scripts/wsl/setup-wsl.sh`.
> In WSL, the next steps are:
> 1. Copy Claude's memory notes (folder `claude-memory/` in the transfer
>    archive) to `~/.claude/projects/<cwd-slug>/memory/`.
> 2. Start the stack (section 4, step 1, with `--build`) and run
>    `scripts/setup-elasticsearch.sh`.
> 3. Run the 10-minute freeze check, then re-run Phase 4 and show the user
>    the results BEFORE starting Phase 5 (the user asked for this).
> 4. Use the full profile by default. A **lite profile** also exists as a
>    fallback (no Logstash, 3 rps, shorter experiments); see section 8 of
>    `docs/PHASES_3_4_5.md`. The engine has a freeze guard, and the Phase 4 and
>    Phase 5 runners repeat freeze-hit experiments automatically. Tests: 17 for
>    the AIOps engine and 16 for the remediation engine, all passing.

> **Update 12 Dec 2026 (WSL2, full profile): Phase 4 is DONE and verified.**
> * WSL: 8 CPUs, 8.7 GB RAM. The freeze check under traffic was clean, and no
>   host stalls occurred in any run.
> * **Final result `evaluation/runs/phase4-rca-final` (5 reps per scenario, final
>   code, strict scorer): 30/30 passed, 0 invalid.**
>   * 35 incidents: 30 experiments plus 5 second incidents from the two-fault scenario. None are stray.
>   * Every category matches the injected fault.
>   * Median fault → incident time is 15 s.
>
> | scenario | passed | probable source | category | median conf. |
> |---|---|---|---|---|
> | payment latency (timeouts) | 5/5 | payment-service | latency_degradation | 0.88 |
> | notification only | 5/5 | notification-service | service_failure | 0.88 |
> | two unrelated faults | 5/5 | user-service + notification-service (separate incidents) | service_failure / latency_degradation | 0.69 |
> | conflicting origins | 5/5 | uncertain (expected) | unknown | 0.28 |
> | payment HTTP 500 | 5/5 | payment-service | service_failure | 0.69 |
> | product DB failure | 5/5 | product-service | dependency_failure | 0.69 |
>
> Defects found and fixed on the way. Each has a regression test; the engine now has 20 tests:
> 1. **Mixed-precision onset** (`app/rca/analyzer.py`). A service with only a
>    window-start onset (15 s granular) beat exact log onsets. Window-only
>    onsets are now ranked by the window end.
> 2. **Leaf bonus over best-effort edges** (analyzer). It ignored failing
>    dependencies named in the anomaly's `downstream_errors_by_target`.
> 3. **Concurrent-incident grouping** (`app/rca/incident_manager.py`). When
>    user-service and notification-service failed together, order-service and
>    api-gateway joined the wrong incident, which then blamed user-service. A
>    tie between incidents now prefers the incident containing the dependency the anomaly's
>    errors name, then the one sharing the most direct dependencies.
> 4. **Concurrent-incident evidence** (analyzer, `analyze(concurrent=...)`).
>    Services owned by another active incident are not candidates, and requests
>    starting there are set aside as explained by that incident.
> * **Stricter scorer** (`evaluation/evaluate_rca.py`). The old one passed a wrong
>   answer. It now also checks that no incident blames a service without a fault, and that
>   the two-fault scenario names each source in its own incident.
> * Earlier runs (`phase4-rca-wsl`, `phase4-rca-wsl-notif`) are superseded by
>   `phase4-rca-final`.
> * Next: Phase 5 (section 4, step 4).

> **Update 12 Dec 2026 (afternoon): Phase 5 is DONE and verified on minikube (WSL2, full profile).**
> * Cluster: `minikube start --driver=docker --cpus=4 --memory=4096`. Logs ship from the cluster to the host Logstash.
> * RBAC: all checks in `scripts/k8s/verify-rbac.sh` pass. The remediation engine can only get, patch
>   and scale deployments and delete pods in `aegisops`. The AIOps engine has no Kubernetes token.
> * **Final results** (reports in `infrastructure/k8s/reports/phase5-final-*.md`, engine code with all fixes):
>
> | scenario | passed | what happened |
> |---|---|---|
> | faulty_release | 5/5 | bad_release (0.94) → rollback → verified → resolved; detected 26–40 s, MTTR 98–137 s |
> | unhealthy_replica | 2/2 | unhealthy_replica → sick pod deleted → resolved (MTTR ~100 s) |
> | resource_pressure | 2/2 | resource_pressure → bounded scale-up → resolved; recurrence escalated (cooldown), not scaled again |
> | unknown_incident (DB outage) | 2/2 | dependency_failure, no rule → escalated, no action |
> | failed_remediation | 2/2 | rollback lands on another faulty revision → verification fails → escalated, not retried |
> | cooldown_violation | 2/2 | second replica failure 135–196 s after the first action → escalated (cooldown), no second action |
>
> * Engine defects found by the first live pass, each fixed with a regression test (27 engine tests, 16 remediation):
>   1. **Re-deploy of a previously seen version not treated as a release.** "Version changed" meant
>      "never seen in 6 h". It now compares with the version running just before the rollout.
>   2. **Deploys after onset accepted as the cause** (up to onset + 60 s). Now onset + 10 s,
>      because pods log `service_started` before they serve traffic.
>   3. **Restore to a known-good version blamed as a bad release.** The engine would have rolled back
>      *to the faulty version*. Fixed in two ways: (a) version track record from the logs (≥ 200 requests,
>      ≤ 10 % 5xx before the change means a restore, not a suspect release); (b) a single failing pod whose
>      healthy peer runs the same version means `unhealthy_replica`, not `bad_release`.
>   4. **Escalated incidents stopped absorbing symptoms.** A still-failing service then opened a new
>      incident that automation could act on again (only the cooldown prevented a second rollback).
>      Escalated incidents now absorb related anomalies within the grouping window.
> * Config: the cluster cooldown is back to the policy default of **300 s**. The 120 s "demo value" was
>   shorter than one detect → remediate → detect cycle (135–196 s), so a cooldown violation could never
>   occur. The other scenarios ran at 120 s, which doesn't affect them: the runner waits for the cooldown
>   to expire before each experiment.
> * Runner (`scripts/k8s/run_scenarios.py`): `--warmup` (default 480 s, the engine's baseline needs it),
>   waits for escalated incidents to go quiet, and `--cooldown` now defaults to 300.
> * Phase 4 is unaffected: a replay of `phase4-rca-final` through the new code still gives 30/30.
> * Next: write-up (section 4, step 5).

> **Update 12 Dec 2026 (evening): write-up PDFs done.** In `docs/`:
> * `AegisOps_Project_Report.pdf`: what the system does, every test and its results (Phases 1–5).
> * `AegisOps_How_It_Works.pdf`: a plain-language explainer, including incident INC-0022 second by second.
> * `AegisOps_Phase6_CICD_Guide.pdf`: step-by-step Phase 6 covering GitHub, Jenkins in Docker on the minikube network,
>   Docker Hub, Ansible, the webhook through ngrok, demos and a checklist. Its Node test, smoke test, Jenkins image,
>   kubeconfig address and Ansible syntax were verified on this machine; a full Jenkins run was not.
> * `AegisOps_Viva_Demo_Guide.pdf`: a 22-minute viva run sheet. Its demos 1 and 2 were rehearsed live on 12 Dec: INC-0043 rolled back
>   and resolved about 2 min after the deploy; INC-0045 (DB outage) escalated. A small extra incident, INC-0044
>   (notification latency, conf 0.50, escalated, no action), is documented in section 9 of the guide.
> * Sources: `docs/pdf-src/*.md`. Rebuild with `python3 docs/pdf-src/build_pdfs.py` (needs `pip install weasyprint markdown`).
> * Phase 6 itself is not started; it follows the guide. Section 6 of `docs/PHASES_3_4_5.md` is still unfilled
>   (the report PDF holds the result tables).

## 1. Status at a glance

| Phase | Code | Unit tests | Live test | State |
|---|---|---|---|---|
| Prerequisite fixes to Phase 1/2 code (logging, faults, health, DB schema, ELK) | done | – | verified | **done** |
| 3: anomaly detection | done | pass | 14/14 faults detected | **done** (score report written) |
| 4: probable root cause analysis | done | 20/20 pass | 30/30 (`phase4-rca-final`, WSL) | **done** |
| 5: Kubernetes + automated remediation | done | 27 + 16 pass | 15/15 scenario runs (`phase5-final-*`, minikube on WSL) | **done** |
| Final report and explainer PDF | – | – | – | **after testing** |

## 2. Results so far

### Phase 3: detection

5 repetitions each of payment HTTP 500, payment latency and product DB outage
(run `evaluation/runs/phase3-main`, current configuration):

| fault | detected | median detection delay |
|---|---|---|
| payment HTTP 500 | 5/5 | 12 s |
| payment latency | 5/5 | 20 s |
| product DB failure | 4/4 | 16 s |

* Ensemble precision: 0.95.
* The remaining "false positives" are real service freezes caused by the VM
  stalls described below, so they are not detector noise.
* Per-detector table: `services/anomaly-detection/evaluation/runs/phase3-main/evaluation_replay.md`.

### Phase 4: RCA

* Experiments that started from a clean state got the right answer:
  * payment 500 → payment-service (confidence 0.69)
  * payment latency → payment-service (0.88)
  * product DB → product-service, category dependency_failure (0.69–0.72)
* Fixed today:
  * Incident fragmentation: upstream services now stay in their incident.
  * Host-wide degradation becomes one "shared cause" incident, reported as uncertain.
  * Evidence is anchored on the incident's start.
  * The lowered slow-request threshold now applies only to the services whose latency is anomalous.
* The 12-run scenario test (`evaluation/runs/phase4-rca`) is **invalid**:
  every run overlapped a 27–201 s VM freeze. The scorer now detects freezes
  and excludes those runs automatically.

## 3. Blocking issue: VirtualBox VM freezes

From about 16:30 UTC the host repeatedly **paused the whole VM for 1–3
minutes, every 3–5 minutes**. Evidence:

* kernel `rcu_preempt kthread starved` messages
* gaps in the engine log
* the stall monitor

The VM itself is idle during these freezes (CPU 85–90 % idle, no memory
pressure), so the cause is on the Windows host. Already tried: power
throttling disabled for VirtualBox, Best-performance power mode, laptop
plugged in. There is no turtle icon, so VirtualBox is not running on Hyper-V.

**To do on the host before testing again:**

1. Add a Windows Defender exclusion for `C:\Users\<you>\VirtualBox VMs` and
   `C:\Program Files\Oracle\VirtualBox`.
2. Check Task Manager → Memory. If it is above ~85 %, close apps on Windows.
3. A host reboot before starting may also help.

## 4. Resume checklist (tomorrow)

Start Claude Code in `/home/khsudhir/AegisOps` and say:
**"Read docs/PROGRESS.md and continue from section 4."** Claude also keeps
its own memory notes for this project.

1. **Start the stack**, if it is not already running:
   ```
   cd ~/AegisOps
   docker compose -f docker-compose.yml up -d
   docker compose -f docker-compose.logging.yml up -d elasticsearch logstash filebeat
   docker compose -f docker-compose.monitoring.yml up -d prometheus
   ```
2. **Freeze check, 10 minutes.** It must report no stalls of 10 s or more before testing:
   ```
   python3 -c "import time;s=l=time.time();g=[]
   while time.time()-s<600:
       time.sleep(1);n=time.time();d=n-l-1;l=n
       g+=[round(d,1)] if d>=2 else []
   print('stalls:',g or 'none')"
   ```
3. **Phase 4 re-run**, about 55 min, then scoring:
   ```
   cd services/anomaly-detection
   venv/bin/python evaluation/run_rca_scenarios.py --reps 2 --run-dir evaluation/runs/phase4-rca-2
   venv/bin/python evaluation/evaluate_rca.py evaluation/runs/phase4-rca-2
   ```
   Re-run any scenario marked "invalid (host stall)" with `--only <scenario>`.
4. **Phase 5.**
   * Stop the compose app services and compose Prometheus. Keep ES, Logstash and Filebeat.
   * Then:
     ```
     minikube start
     scripts/k8s/build-images.sh
     scripts/k8s/deploy.sh
     scripts/k8s/verify-rbac.sh
     python3 scripts/k8s/run_scenarios.py faulty_release --reps 5
     python3 scripts/k8s/run_scenarios.py unhealthy_replica resource_pressure unknown_incident failed_remediation cooldown_violation
     ```
   * Still to add before running: stall detection in `scripts/k8s/run_scenarios.py`.
5. **Write up.**
   * Fill section 6 of `docs/PHASES_3_4_5.md` with the result tables.
   * Write the final project report ("what it is and how to run it").
   * Write a separate explainer PDF of how everything works.
   * Restart Kibana: `docker start aiops-kibana`.

## 5. Where things are

| Area | Location |
|---|---|
| Shared logging, faults, health (Node) | `shared/observability/observability.js`, copied into the services by `scripts/sync-shared.sh` |
| Detection and RCA engine (Python) | `services/anomaly-detection/app/`, config `config/aiops.yaml`, API and dashboard on port 8000 |
| Evaluation scripts and runs | `services/anomaly-detection/evaluation/` |
| Remediation engine | `services/remediation-engine/` (policy: `config/policy.yaml`) |
| Kubernetes manifests | `infrastructure/k8s/` (scripts in `scripts/k8s/`) |
| Fault injection, traffic, stall monitor | `scripts/fault-injection/fault.py`, `scripts/traffic_generator.py`, `scripts/stall_monitor.py` |
| Docs | `docs/PHASES_3_4_5.md` (design), this file (progress) |

Changes to existing Phase 1/2 behaviour (needed for later phases):

* Logs go to the new index `aiops-logs-v2-*`.
* The order service returns 502/504 when payment fails, instead of 409.
* The payment fault logic was de-duplicated (`PAYMENT_PROCESSING_MS`).
* The DB init script creates all 5 tables.
* The compose healthchecks use `127.0.0.1`.
* The stale `order-service/pp.js` was removed.

Containers stopped today to free RAM (restart with `docker start <name>`):

* `aiops-kibana`, `aiops-grafana`, `aiops-cadvisor`, `aiops-node-exporter`
* the calculator project containers

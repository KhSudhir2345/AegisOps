"""
Remediation decision engine (Phase 5.2 / 5.5 / 5.7).

Input: Phase 4 incidents (polled from the AIOps engine API).
Output per incident: execute | require_approval | escalate.

Safety controls
  * preconditions: incident open/investigating, RCA settled, confidence above
    the rule minimum, target deployment allowlisted and present, previous
    revision exists (checked by the action), nothing in progress for it;
  * cooldown: at most one action per service per cooldown period - an
    incident that needs action during cooldown is escalated;
  * retry limit: each allowed action at most once per incident, at most
    max_attempts_per_incident in total, then escalate;
  * blast radius: one action at a time (single worker), never remove the
    last ready replica, scaling bounded by min/max replicas;
  * human approval for rules that require it (approve/reject endpoints);
  * dry-run mode and a kill switch that disables automatic remediation;
  * audit record for every decision and action (file + Elasticsearch).
"""

import json
import logging
import queue
import threading
import time
import uuid
from datetime import datetime, timezone

import requests

from app.actions import PreconditionFailed
from app.audit import now_iso

log = logging.getLogger(__name__)


def parse_ts(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


class IncidentApi:
    """Client of the AIOps engine (Phase 3/4) REST API."""

    def __init__(self, base_url):
        self.base_url = base_url
        self.session = requests.Session()

    def active_incidents(self):
        r = self.session.get(f"{self.base_url}/incidents",
                             params={"status": "open,investigating", "full": "true"}, timeout=10)
        r.raise_for_status()
        return r.json()

    def get(self, incident_id):
        r = self.session.get(f"{self.base_url}/incidents/{incident_id}", timeout=10)
        r.raise_for_status()
        return r.json()

    def update(self, incident_id, status=None, note="", remediation=None, resolution=None):
        body = {"status": status, "actor": "remediation-engine", "note": note}
        if remediation:
            body["remediation"] = remediation
        if resolution:
            body["resolution"] = resolution
        r = self.session.post(f"{self.base_url}/incidents/{incident_id}/status", json=body, timeout=10)
        if r.status_code not in (200, 409):
            r.raise_for_status()
        return r.json()


class RemediationEngine:

    def __init__(self, settings, policy, actions, verifier, audit, incident_api, notifier=None, clock=time.time):
        self.settings = settings
        self.policy = policy
        self.actions = actions
        self.verifier = verifier
        self.audit = audit
        self.api = incident_api
        self.notifier = notifier
        self.clock = clock
        self.opts = settings.options
        self.state_file = settings.DATA_DIR / "state.json"
        self.lock = threading.RLock()
        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.state = {"incidents": {}, "cooldowns": {}, "approvals": {},
                      "control": {"auto_remediation": settings.AUTO_REMEDIATION_ENABLED,
                                  "dry_run": settings.DRY_RUN}}
        self._load()

    # ------------------------------------------------------------------
    # state
    # ------------------------------------------------------------------

    def _load(self):
        if self.state_file.exists():
            try:
                saved = json.loads(self.state_file.read_text())
                for key in ("incidents", "cooldowns", "approvals"):
                    self.state[key] = saved.get(key, {})
            except ValueError:
                pass

    def _save(self):
        with self.lock:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, default=str, indent=1))
            tmp.replace(self.state_file)

    def _record(self, incident_id):
        return self.state["incidents"].setdefault(incident_id, {
            "status": "new", "attempts": [], "tried_actions": [], "first_seen": now_iso()})

    @property
    def control(self):
        return self.state["control"]

    def set_control(self, auto_remediation=None, dry_run=None, actor="api"):
        with self.lock:
            if auto_remediation is not None:
                self.control["auto_remediation"] = bool(auto_remediation)
            if dry_run is not None:
                self.control["dry_run"] = bool(dry_run)
            self._save()
        self.audit.record(None, "control_changed", actor=actor, parameters=dict(self.control))
        return dict(self.control)

    # ------------------------------------------------------------------
    # polling and decisions
    # ------------------------------------------------------------------

    def poll_once(self):
        try:
            incidents = self.api.active_incidents()
        except requests.RequestException as error:
            log.warning("AIOps engine unreachable: %s", error)
            return
        for incident in incidents:
            if incident.get("platform") and incident["platform"] != self.settings.PLATFORM:
                continue
            record = self._record(incident["incident_id"])
            if record["status"] != "new" or not incident.get("rca_ready"):
                continue
            # Give RCA time to settle before escalating an uncertain incident.
            if incident.get("uncertain"):
                age = self.clock() - parse_ts(incident["created_at"]).timestamp()
                if age < self.opts.get("uncertain_decision_delay_seconds", 60):
                    continue
            record["status"] = "queued"
            self._save()
            self.queue.put(incident["incident_id"])
        self._expire_approvals()

    def decide(self, incident):
        """Return (decision, rule, reason) without side effects."""
        if incident.get("status") not in ("open", "investigating"):
            return "skip", None, f"incident is {incident.get('status')}"

        rule, reason = self.policy.match(incident)
        if rule is None:
            return "escalate", None, reason

        if not self.control.get("auto_remediation", True):
            return "escalate", rule, "automatic remediation disabled (kill switch)"

        service = incident["probable_source"]
        last = self.state["cooldowns"].get(service)
        cooldown = self.opts.get("cooldown_seconds", 300)
        if last and self.clock() - last < cooldown:
            return "escalate", rule, (f"cooldown violation: {service} was remediated "
                                      f"{int(self.clock() - last)}s ago (cooldown {cooldown}s)")

        try:
            self.actions.get_deployment(service)
        except PreconditionFailed as error:
            return "escalate", rule, str(error)
        except Exception as error:
            return "escalate", rule, f"target deployment {service} not available: {error}"

        if rule.get("requires_approval"):
            return "require_approval", rule, reason + " (human approval required)"
        return "execute", rule, reason

    def handle(self, incident_id):
        incident = self.api.get(incident_id)
        decision, rule, reason = self.decide(incident)
        rule_name = rule.get("name") if rule else "default"
        base = {"incident_status": incident.get("status"), "probable_source": incident.get("probable_source"),
                "category": incident.get("category"), "confidence": incident.get("confidence"), "reason": reason}
        self.audit.record(incident_id, f"decision:{decision}", rule=rule_name, details=base,
                          dry_run=self.control.get("dry_run", False))
        record = self._record(incident_id)

        if decision == "skip":
            record["status"] = "skipped"
        elif decision == "escalate":
            self.escalate(incident, reason, rule_name)
        elif decision == "require_approval":
            approval_id = f"APR-{uuid.uuid4().hex[:8]}"
            self.state["approvals"][approval_id] = {
                "approval_id": approval_id, "incident_id": incident_id, "rule": rule_name,
                "actions": rule.get("actions", []), "requested_at": now_iso(), "status": "pending",
                "summary": incident.get("summary"),
            }
            record["status"] = "awaiting_approval"
            self.api.update(incident_id, None, remediation={
                "time": now_iso(), "action": ",".join(rule.get("actions", [])), "outcome": "awaiting_approval",
                "summary": f"{rule_name}: waiting for human approval ({approval_id})"})
        else:
            self.execute(incident, rule)
        self._save()

    # ------------------------------------------------------------------
    # execution
    # ------------------------------------------------------------------

    def execute(self, incident, rule, actor="remediation-engine"):
        incident_id = incident["incident_id"]
        service = incident["probable_source"]
        record = self._record(incident_id)
        dry_run = self.control.get("dry_run", False)
        max_attempts = self.opts.get("max_attempts_per_incident", 2)
        affected = [s for s in incident.get("affected_services", [])
                    if s in self.opts.get("allowed_deployments", [])] or [service]

        for action in rule.get("actions", []):
            if action in record["tried_actions"]:
                continue                                   # never repeat the same action
            if len(record["attempts"]) >= max_attempts:
                break
            params = {"name": service, "dry_run": dry_run}
            if action == "delete_pod":
                params["pod"] = (incident.get("action_target") or {}).get("pod")
            if action == "scale_up":
                params["max_replicas"] = (rule.get("limits") or {}).get("max_replicas")

            record["tried_actions"].append(action)
            record["status"] = "executing"
            self._save()
            started = self.clock()
            self.api.update(incident_id, "mitigating", note=f"executing {action} on {service} ({rule['name']})")
            try:
                result = self.actions.execute(action, **params)
            except PreconditionFailed as error:
                self.audit.record(incident_id, "action_refused", actor=actor, rule=rule["name"], action=action,
                                  parameters=params, outcome="precondition_failed", details={"error": str(error)},
                                  dry_run=dry_run)
                record["attempts"].append({"action": action, "outcome": "precondition_failed", "error": str(error)})
                continue
            except Exception as error:
                self.audit.record(incident_id, "action_failed", actor=actor, rule=rule["name"], action=action,
                                  parameters=params, outcome="error", details={"error": str(error)}, dry_run=dry_run)
                record["attempts"].append({"action": action, "outcome": "error", "error": str(error)})
                continue

            self.state["cooldowns"][service] = self.clock()
            self.audit.record(incident_id, "action_executed", actor=actor, rule=rule["name"], action=action,
                              parameters=result, outcome="submitted", dry_run=dry_run)
            verification = self.verifier.verify(service, incident, affected, dry_run=dry_run)
            elapsed = round(self.clock() - started, 1)
            outcome = verification["outcome"]
            attempt = {"action": action, "parameters": result, "outcome": outcome,
                       "verification": verification, "seconds": elapsed}
            record["attempts"].append(attempt)
            self.audit.record(incident_id, "verification", actor=actor, rule=rule["name"], action=action,
                              parameters=result, outcome=outcome, details=verification, dry_run=dry_run)

            summary = f"{action} on {service}: {outcome} ({verification.get('reason')})"
            remediation = {"time": now_iso(), "action": action, "parameters": result, "outcome": outcome,
                           "summary": summary, "verification": verification, "actor": actor}
            if outcome == "resolved":
                record["status"] = "resolved"
                self.api.update(incident_id, "resolved", note=summary, remediation=remediation,
                                resolution=f"remediated by {action}")
                return "resolved"
            if outcome == "skipped":          # dry-run
                record["status"] = "dry_run"
                self.api.update(incident_id, "investigating", note=summary, remediation=remediation)
                return "dry_run"
            self.api.update(incident_id, None, remediation=remediation)

        self.escalate(self.api.get(incident_id),
                      f"remediation did not restore health after {len(record['attempts'])} attempt(s): "
                      + "; ".join(f"{a['action']}={a['outcome']}" for a in record["attempts"]),
                      rule["name"])
        return "escalated"

    # ------------------------------------------------------------------
    # escalation and approvals
    # ------------------------------------------------------------------

    def escalate(self, incident, reason, rule_name="default"):
        incident_id = incident["incident_id"]
        record = self._record(incident_id)
        record["status"] = "escalated"
        record["escalation_reason"] = reason
        evidence = {
            "summary": incident.get("summary"),
            "probable_source": incident.get("probable_source"),
            "best_candidate": incident.get("best_candidate"),
            "confidence": incident.get("confidence"),
            "category": incident.get("category"),
            "affected_services": incident.get("affected_services"),
            "confirmed_facts": incident.get("confirmed_facts", [])[:10],
            "hypotheses": incident.get("hypotheses", [])[:3],
            "attempts": record.get("attempts", []),
        }
        self.audit.record(incident_id, "escalated", rule=rule_name, outcome="escalated",
                          details={"reason": reason, "evidence": evidence})
        self.api.update(incident_id, "escalated", note=f"escalated to on-call: {reason}",
                        remediation={"time": now_iso(), "action": "escalate", "outcome": "escalated",
                                     "summary": reason})
        if self.notifier:
            self.notifier.notify(incident, reason)
        self._save()

    def decide_approval(self, approval_id, approve, actor="human"):
        with self.lock:
            approval = self.state["approvals"].get(approval_id)
            if not approval or approval["status"] != "pending":
                return None, "approval not found or not pending"
            approval["status"] = "approved" if approve else "rejected"
            approval["decided_by"] = actor
            approval["decided_at"] = now_iso()
            self._save()
        self.audit.record(approval["incident_id"], f"approval_{approval['status']}", actor=actor,
                          rule=approval["rule"], parameters={"approval_id": approval_id})
        incident = self.api.get(approval["incident_id"])
        if approve:
            rule = next(r for r in self.policy.rules if r.get("name") == approval["rule"])
            threading.Thread(target=self._run_approved, args=(incident, rule, actor), daemon=True).start()
        else:
            self.escalate(incident, f"remediation rejected by {actor}", approval["rule"])
        return approval, None

    def _run_approved(self, incident, rule, actor):
        with self.lock:   # still one action at a time
            self.execute(incident, rule, actor=f"remediation-engine (approved by {actor})")
            self._save()

    def _expire_approvals(self):
        timeout = self.opts.get("approval_timeout_seconds", 900)
        for approval in list(self.state["approvals"].values()):
            if approval["status"] == "pending" and \
                    self.clock() - parse_ts(approval["requested_at"]).timestamp() > timeout:
                approval["status"] = "expired"
                self.escalate(self.api.get(approval["incident_id"]), "approval request expired",
                              approval["rule"])

    # ------------------------------------------------------------------

    def worker(self):
        while not self.stop_event.is_set():
            try:
                incident_id = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            try:
                with self.lock:
                    self.handle(incident_id)
            except Exception as error:
                log.exception("handling %s failed", incident_id)
                self.audit.record(incident_id, "engine_error", outcome="error", details={"error": str(error)})
                self._record(incident_id)["status"] = "error"
                self._save()

    def run_forever(self):
        threading.Thread(target=self.worker, daemon=True, name="remediation-worker").start()
        while not self.stop_event.is_set():
            self.poll_once()
            self.stop_event.wait(self.settings.POLL_SECONDS)


class Notifier:
    """Escalation channels: Notification Service entry and/or a webhook."""

    def __init__(self, notification_url="", ops_user_id=1, webhook_url=""):
        self.notification_url = notification_url.rstrip("/")
        self.ops_user_id = ops_user_id
        self.webhook_url = webhook_url

    def notify(self, incident, reason):
        message = (f"[AegisOps] {incident['incident_id']} escalated: {reason}. "
                   f"{incident.get('summary') or ''}")[:1000]
        if self.notification_url:
            try:
                requests.post(f"{self.notification_url}/notifications", timeout=5, json={
                    "userId": self.ops_user_id, "type": "INCIDENT_ESCALATION", "message": message}).raise_for_status()
            except requests.RequestException as error:
                log.warning("notification-service escalation failed: %s", error)
        if self.webhook_url:
            try:
                requests.post(self.webhook_url, json={"text": message}, timeout=5)
            except requests.RequestException as error:
                log.warning("webhook escalation failed: %s", error)

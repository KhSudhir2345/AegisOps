from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.actions import KubeActions, PreconditionFailed
from app.audit import AuditLog
from app.config import Settings
from app.engine import RemediationEngine
from app.policy import Policy


def incident(**kw):
    base = {"incident_id": "INC-0001", "status": "investigating", "platform": "k8s", "rca_ready": True,
            "created_at": datetime.now(timezone.utc).isoformat(), "probable_source": "payment-service",
            "category": "bad_release", "confidence": 0.9, "uncertain": False,
            "affected_services": ["payment-service", "order-service"], "anomalies": [],
            "action_target": {"service": "payment-service"}, "summary": "test"}
    base.update(kw)
    return base


class FakeApi:
    def __init__(self, inc):
        self.inc = inc
        self.updates = []

    def active_incidents(self):
        return [self.inc]

    def get(self, _id):
        return self.inc

    def update(self, _id, status=None, note="", remediation=None, resolution=None):
        self.updates.append((status, note, remediation))
        if status:
            self.inc["status"] = status
        return self.inc


class FakeActions:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail or {}

    def get_deployment(self, name):
        return SimpleNamespace(name=name)

    def execute(self, action, **kw):
        self.calls.append((action, kw))
        if action in self.fail:
            raise PreconditionFailed(self.fail[action])
        return {"deployment": kw["name"], "action": action}


class FakeVerifier:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)

    def verify(self, deployment, incident, services, dry_run=False):
        if dry_run:
            return {"outcome": "skipped", "reason": "dry-run"}
        return {"outcome": self.outcomes.pop(0), "reason": "test"}


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    return Settings()


def build(settings, inc, outcomes=("resolved",), fail=None, now=[1000.0]):
    api = FakeApi(inc)
    actions = FakeActions(fail)
    engine = RemediationEngine(settings, Policy(settings.rules, settings.options), actions,
                               FakeVerifier(outcomes), AuditLog(settings.DATA_DIR / "audit.jsonl"), api,
                               clock=lambda: now[0])
    return engine, api, actions


def decisions(engine):
    return [a["decision"] for a in engine.audit.tail()]


def test_policy_matching(settings):
    policy = Policy(settings.rules, settings.options)
    assert policy.match(incident())[0]["name"] == "rollback-bad-release"
    assert policy.match(incident(confidence=0.6))[0]["name"] == "rollback-bad-release-needs-approval"
    assert policy.match(incident(category="unhealthy_replica", confidence=0.8))[0]["actions"][0] == "delete_pod"
    rule, reason = policy.match(incident(category="dependency_failure"))
    assert rule is None and "no remediation rule" in reason
    rule, reason = policy.match(incident(probable_source=None, uncertain=True))
    assert rule is None and "uncertain" in reason
    rule, _ = policy.match(incident(probable_source="postgres"))
    assert rule is None


def test_non_allowlisted_action_rejected():
    with pytest.raises(ValueError):
        Policy([{"name": "bad", "match": {}, "actions": ["kubectl_exec"]}], {})


def test_successful_rollback_resolves(settings):
    engine, api, actions = build(settings, incident())
    engine.handle("INC-0001")
    assert actions.calls[0][0] == "rollback_deployment"
    assert api.inc["status"] == "resolved"
    assert "action_executed" in decisions(engine) and "verification" in decisions(engine)


def test_failed_rollback_is_not_repeated_and_escalates(settings):
    engine, api, actions = build(settings, incident(), outcomes=("failed", "failed"))
    engine.handle("INC-0001")
    assert [c[0] for c in actions.calls] == ["rollback_deployment"]     # not retried
    assert api.inc["status"] == "escalated"
    assert decisions(engine)[-1] == "escalated"


def test_replica_rule_tries_next_action_then_stops_at_limit(settings):
    inc = incident(category="unhealthy_replica", action_target={"pod": "payment-abc"})
    engine, api, actions = build(settings, inc, outcomes=("failed", "failed"))
    engine.handle("INC-0001")
    assert [c[0] for c in actions.calls] == ["delete_pod", "rollout_restart"]
    assert actions.calls[0][1]["pod"] == "payment-abc"
    assert api.inc["status"] == "escalated"


def test_unknown_incident_escalated_without_action(settings):
    engine, api, actions = build(settings, incident(category="unknown", probable_source=None, uncertain=True))
    engine.handle("INC-0001")
    assert actions.calls == [] and api.inc["status"] == "escalated"


def test_kill_switch_and_dry_run(settings):
    engine, api, actions = build(settings, incident())
    engine.set_control(auto_remediation=False)
    engine.handle("INC-0001")
    assert actions.calls == [] and api.inc["status"] == "escalated"

    engine, api, actions = build(settings, incident(incident_id="INC-0002"))
    engine.set_control(auto_remediation=True, dry_run=True)
    engine.handle("INC-0002")
    assert actions.calls[0][1]["dry_run"] is True and api.inc["status"] == "investigating"


def test_cooldown_violation_escalates(settings):
    clock = [1000.0]
    engine, api, actions = build(settings, incident(), now=clock)
    engine.handle("INC-0001")
    assert api.inc["status"] == "resolved"
    clock[0] += 60
    api.inc = incident(incident_id="INC-0002")
    engine.handle("INC-0002")
    assert len(actions.calls) == 1 and api.inc["status"] == "escalated"
    assert "cooldown" in engine.state["incidents"]["INC-0002"]["escalation_reason"]


def test_approval_flow(settings):
    engine, api, actions = build(settings, incident(confidence=0.6))
    engine.handle("INC-0001")
    assert actions.calls == []
    approval = next(iter(engine.state["approvals"].values()))
    assert approval["status"] == "pending"
    engine.decide_approval(approval["approval_id"], approve=False, actor="alice")
    assert api.inc["status"] == "escalated" and actions.calls == []


def test_delete_pod_never_removes_last_ready_replica():
    def pod(name, ready):
        return SimpleNamespace(metadata=SimpleNamespace(name=name),
                               status=SimpleNamespace(conditions=[SimpleNamespace(type="Ready", status=str(ready))]))
    core = SimpleNamespace(list_namespaced_pod=lambda ns, label_selector: SimpleNamespace(
        items=[pod("p1", True), pod("p2", False)]), delete_namespaced_pod=lambda *a: None)
    apps = SimpleNamespace(read_namespaced_deployment=lambda n, ns: SimpleNamespace(spec=SimpleNamespace(replicas=2)))
    acts = KubeActions("aegisops", ["payment-service"], apps_api=apps, core_api=core)
    with pytest.raises(PreconditionFailed):
        acts.delete_pod("payment-service", pod="p1")          # p2 is not ready
    assert acts.delete_pod("payment-service", pod="p2")["pod"] == "p2"
    with pytest.raises(PreconditionFailed):
        acts.execute("delete_namespace", name="payment-service")
    with pytest.raises(PreconditionFailed):
        acts.get_deployment("postgres")


def test_scale_up_bounded():
    state = {"replicas": 5}
    apps = SimpleNamespace(
        read_namespaced_deployment=lambda n, ns: SimpleNamespace(spec=SimpleNamespace(replicas=state["replicas"])),
        patch_namespaced_deployment_scale=lambda n, ns, body: state.update(replicas=body["spec"]["replicas"]))
    acts = KubeActions("aegisops", ["payment-service"], {"min_replicas": 1, "max_replicas": 5, "step": 1},
                       apps_api=apps, core_api=SimpleNamespace())
    with pytest.raises(PreconditionFailed):
        acts.scale_up("payment-service")
    state["replicas"] = 2
    assert acts.scale_up("payment-service")["to_replicas"] == 3

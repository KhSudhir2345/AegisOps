from datetime import datetime, timedelta, timezone

from app.config import settings
from app.rca.analyzer import RCAAnalyzer
from app.rca.dependency_graph import DependencyGraph
from app.rca.incident_manager import IncidentManager
from app.storage.stores import IncidentStore

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.isoformat()


def log(service, t, rid=None, status=None, level=30, event="http_request", rt=10, downstream=None, pod=None, version="1.0.0"):
    return {"timestamp": iso(t), "service": service, "pod": pod or f"{service}-a", "version": version,
            "level_num": level, "event_type": event, "status_code": status, "response_time": rt,
            "request_id": rid, "downstream_service": downstream, "url": "/x", "is_infra": False}


class FakeES:
    def __init__(self, logs, starts=(), track=None):
        self.logs = logs
        self.starts = list(starts)
        self.track = track or {}          # {version: {"requests", "server_errors"}} before a change

    def version_track_record(self, service, start, end):
        return self.track

    def fetch_problem_logs(self, start, end, slow_ms=2000):
        return [l for l in self.logs if (l["status_code"] or 0) >= 500 or l["level_num"] >= 50
                or (l["response_time"] or 0) >= slow_ms]

    def fetch_logs_by_request_ids(self, ids):
        return [l for l in self.logs if l["request_id"] in ids]

    def fetch_events(self, types, start, end, services=None):
        return [s for s in self.starts if not services or s["service"] in services]


def graph():
    return DependencyGraph(settings.dependencies, settings.SERVICES)


def anomaly(service, offset=0, **extra):
    a = {"anomaly_id": f"A-{service}-{offset}", "service": service, "platform": "compose",
         "window_start": iso(T0 + timedelta(seconds=offset)), "window_end": iso(T0 + timedelta(seconds=offset + 15)),
         "severity": "high", "score": 0.8, "detectors": ["zscore", "threshold"],
         "contributing_features": {"server_error_rate": 9.0}, "baseline": {"server_error_rate": 0.0},
         "observed": {"server_error_rate": 0.6}, "consecutive_windows": 1, "supporting_data": {"pods": {}}}
    a.update(extra)
    return a


def payment_500_logs(n=20):
    logs = []
    for i in range(n):
        t = T0 + timedelta(seconds=1 + i * 0.5)
        rid = f"r{i}"
        logs += [
            log("payment-service", t, rid, 500, 50, "http_server_error"),
            log("payment-service", t, rid, None, 50, "internal_error"),
            log("order-service", t + timedelta(milliseconds=3), rid, None, 50, "downstream_error", downstream="payment-service"),
            log("order-service", t + timedelta(milliseconds=4), rid, 502, 50, "http_server_error"),
            log("api-gateway", t + timedelta(milliseconds=6), rid, 502, 50, "http_server_error"),
        ]
    return logs


def test_graph_helpers():
    g = graph()
    assert set(g.downstream_of("order-service")) >= {"payment-service", "product-service"}
    assert "order-service" in g.upstream_of("payment-service")
    assert g.is_leaf("payment-service") and not g.is_leaf("order-service")
    assert g.connected("api-gateway", "payment-service")
    assert not g.connected("user-service", "notification-service")


def test_payment_500_is_source_and_upstreams_secondary():
    an = RCAAnalyzer(FakeES(payment_500_logs()), graph(), settings.rca)
    incident = {"anomalies": [anomaly("payment-service"), anomaly("order-service"), anomaly("api-gateway")]}
    result = an.analyze(incident, now=T0 + timedelta(minutes=1))
    assert result["probable_source"] == "payment-service"
    assert result["confidence"] >= 0.5
    scores = {h["service"]: h["score"] for h in result["hypotheses"]}
    assert scores["payment-service"] > scores["order-service"] and scores["payment-service"] > scores["api-gateway"]
    assert any(e["type"] == "trace_origin" for e in result["evidence"])
    assert result["category"] == "service_failure"


def test_recent_version_change_gives_bad_release_rollback():
    starts = [
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(hours=2)), "version": "1.0.0", "pod": "p-old"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(seconds=40)), "version": "2.0.0-faulty", "pod": "p-new"},
    ]
    an = RCAAnalyzer(FakeES(payment_500_logs(), starts), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("payment-service"), anomaly("order-service")]}, now=T0)
    assert result["probable_source"] == "payment-service"
    assert result["category"] == "bad_release" and result["suggested_action_class"] == "rollback"
    assert result["confidence"] >= 0.75


def test_payment_latency_attributed_to_payment():
    logs = []
    for i in range(10):
        t = T0 + timedelta(seconds=i)
        rid = f"s{i}"
        logs += [
            log("order-service", t + timedelta(seconds=5), rid, None, 50, "downstream_timeout", downstream="payment-service"),
            log("order-service", t + timedelta(seconds=5), rid, 504, 50, "http_server_error", rt=5000),
            log("api-gateway", t + timedelta(seconds=5), rid, 504, 50, "http_server_error", rt=5001),
            log("payment-service", t + timedelta(seconds=6), rid, 201, 30, "http_request", rt=6000),
        ]
    an = RCAAnalyzer(FakeES(logs), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("order-service"), anomaly("payment-service")]}, now=T0)
    assert result["probable_source"] == "payment-service", result["hypotheses"]


def test_conflicting_origins_reported_uncertain():
    logs = []
    for i in range(20):
        t = T0 + timedelta(seconds=i * 0.5)
        rid = f"c{i}"
        if i % 2:
            logs += [log("order-service", t, rid, None, 50, "internal_error"),
                     log("order-service", t, rid, 500, 50, "http_server_error"),
                     log("api-gateway", t, rid, 500, 50, "http_server_error")]
        else:
            logs += [log("payment-service", t, rid, 500, 50, "http_server_error"),
                     log("order-service", t, rid, None, 50, "downstream_error", downstream="payment-service"),
                     log("order-service", t, rid, 502, 50, "http_server_error"),
                     log("api-gateway", t, rid, 502, 50, "http_server_error")]
    an = RCAAnalyzer(FakeES(logs), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("order-service"), anomaly("payment-service")]}, now=T0)
    assert result["uncertain"] and result["probable_source"] is None
    assert result["suggested_action_class"] == "investigate"


def test_replica_specific_failure():
    pods = {"payment-service-a": {"requests": 20, "server_errors": 20}, "payment-service-b": {"requests": 20, "server_errors": 0}}
    logs = [l for l in payment_500_logs() if True]
    an = RCAAnalyzer(FakeES(logs), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("payment-service", supporting_data={"pods": pods})]}, now=T0)
    assert result["category"] == "unhealthy_replica"
    assert result["action_target"]["pod"] == "payment-service-a"


def test_incident_grouping_and_separation(tmp_path):
    g = graph()
    store = IncidentStore(tmp_path / "inc.json")

    class StubAnalyzer:
        def analyze(self, incident, now=None, concurrent=None):
            return {k: None for k in ("probable_source", "action_target", "onset", "best_candidate")} | {
                "confidence": 0.0, "category": "unknown", "suggested_action_class": "investigate",
                "confirmed_facts": [], "hypotheses": [], "evidence": [], "summary": "stub",
                "uncertain": True, "candidates": []}

    mgr = IncidentManager(store, StubAnalyzer(), g, settings.rca, 15)
    now = T0 + timedelta(seconds=30)
    mgr.process([anomaly("payment-service"), anomaly("order-service", 15), anomaly("api-gateway", 15)], now=now)
    assert len(store.list()) == 1
    assert set(store.list()[0]["affected_services"]) == {"payment-service", "order-service", "api-gateway"}

    # unrelated services -> separate incidents
    mgr.process([anomaly("user-service", 30)], now=now)
    mgr.process([anomaly("notification-service", 30)], now=now)
    ids = {i["affected_services"][0]: i["incident_id"] for i in store.list()}
    assert len(store.list()) == 3

    # status machine
    inc, err = mgr.update_status(ids["payment-service"], "mitigating", actor="test")
    assert err is None and inc["status"] == "mitigating"
    inc, err = mgr.update_status(ids["payment-service"], "open", actor="test")
    assert err is not None

    # quiet incidents resolve automatically
    mgr.process([], now=T0 + timedelta(minutes=10))
    statuses = {i["incident_id"]: i["status"] for i in store.list()}
    assert statuses[ids["user-service"]] == "resolved"
    assert statuses[ids["payment-service"]] == "mitigating"   # remediation owns it


def _stub_manager(tmp_path):
    class StubAnalyzer:
        def analyze(self, incident, now=None, concurrent=None):
            return {k: None for k in ("probable_source", "action_target", "onset", "best_candidate")} | {
                "confidence": 0.0, "category": "unknown", "suggested_action_class": "investigate",
                "confirmed_facts": [], "hypotheses": [], "evidence": [], "summary": "stub",
                "uncertain": True, "candidates": [], "shared_cause_suspected": False}
    store = IncidentStore(tmp_path / "inc.json")
    return store, IncidentManager(store, StubAnalyzer(), graph(), settings.rca, 15)


def test_upstream_service_stays_in_its_incident(tmp_path):
    store, mgr = _stub_manager(tmp_path)
    now = T0 + timedelta(seconds=30)
    mgr.process([anomaly("product-service"), anomaly("order-service"), anomaly("api-gateway")], now=now)
    # an unrelated leaf failure starts later; gateway/order keep firing
    mgr.process([anomaly("user-service", 15), anomaly("order-service", 15), anomaly("api-gateway", 15)], now=now)
    product = next(i for i in store.list() if "product-service" in i["affected_services"])
    assert product["anomaly_count"] == 5
    user = next(i for i in store.list() if "user-service" in i["affected_services"])
    assert user["affected_services"] == ["user-service"]


def test_simultaneous_independent_degradation_is_one_shared_cause_incident(tmp_path):
    store, mgr = _stub_manager(tmp_path)
    mgr.process([anomaly(s) for s in ("user-service", "product-service", "payment-service",
                                     "notification-service", "order-service", "api-gateway")],
                now=T0 + timedelta(seconds=30))
    incidents = store.list()
    assert len(incidents) == 1 and incidents[0]["shared_cause_suspected"] is True
    assert len(incidents[0]["affected_services"]) == 6


def test_shared_cause_reported_uncertain():
    logs = []
    for i, svc in enumerate(("user-service", "product-service", "notification-service")):
        for k in range(6):
            logs.append(log(svc, T0 + timedelta(seconds=2 + k), f"{svc}{k}", None, 30, rt=900))
    an = RCAAnalyzer(FakeES(logs), graph(), settings.rca)
    anomalies = [anomaly(s, contributing_features={"latency_p95_ms": 9}, baseline={"latency_p95_ms": 5},
                         observed={"latency_p95_ms": 900})
                 for s in ("user-service", "product-service", "notification-service")]
    result = an.analyze({"anomalies": anomalies}, now=T0 + timedelta(seconds=30))
    assert result["probable_source"] is None and result["shared_cause_suspected"]
    assert "shared cause" in result["summary"]


def test_best_effort_dependency_failure_blames_the_dependency():
    """notification fails; order only logs warn-level best-effort downstream errors.
    order's onset is known only from its anomaly window (15 s granular) and must not
    out-rank notification's exact log onset; naming notification as the target of its
    downstream errors means order is not a 'leaf' (live run phase4-rca-wsl)."""
    logs = []
    for i in range(20):
        t = T0 + timedelta(seconds=4 + i * 0.5)
        rid = f"n{i}"
        logs += [log("notification-service", t, rid, None, 50, "internal_error"),
                 log("notification-service", t, rid, 500, 50, "http_server_error"),
                 log("order-service", t, rid, None, 40, "downstream_error", downstream="notification-service")]
        if i % 3 == 0:
            gid = f"g{i}"
            logs += [log("notification-service", t, gid, 500, 50, "http_server_error"),
                     log("api-gateway", t, gid, 500, 50, "http_server_error")]
    order = anomaly("order-service", contributing_features={"downstream_error_count": 14.0},
                    supporting_data={"pods": {}, "downstream_errors_by_target": {"notification-service": 21}})
    an = RCAAnalyzer(FakeES(logs), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("notification-service"), order]}, now=T0)
    assert result["probable_source"] == "notification-service", result["hypotheses"]
    assert not result["uncertain"]
    assert result["confidence"] >= settings.rca["min_confidence"]


def test_concurrent_incidents_caller_joins_the_incident_its_errors_name(tmp_path):
    """user-service errors and notification latency start together (live run
    phase4-rca-wsl, unrelated_two_services). order-service calls both; its
    errors name user-service, so it (and the gateway behind it) must join the
    user-service incident, not the notification one."""
    store, mgr = _stub_manager(tmp_path)
    order = anomaly("order-service", contributing_features={"server_error_rate": 17.5, "downstream_error_count": 13.3},
                    supporting_data={"pods": {}, "downstream_errors_by_target": {"user-service": 20}})
    for first in (["user-service", "notification-service"], ["notification-service", "user-service"]):
        store, mgr = _stub_manager(tmp_path / "-".join(first))
        mgr.process([anomaly(first[0]), anomaly(first[1]), order, anomaly("api-gateway")], now=T0 + timedelta(seconds=30))
        by_member = {s: i["incident_id"] for i in store.list() for s in i["affected_services"]}
        assert len(store.list()) == 2
        assert by_member["order-service"] == by_member["user-service"]
        assert by_member["api-gateway"] == by_member["user-service"]
        assert by_member["notification-service"] != by_member["user-service"]


def test_concurrent_incident_source_is_not_blamed_again():
    """Even if a mixed caller lands in the notification incident, failures that
    start in user-service (owned by a concurrent incident) are its evidence."""
    logs = []
    for i in range(30):
        t = T0 + timedelta(seconds=1 + i * 0.5)
        rid = f"u{i}"
        logs += [log("user-service", t, rid, 500, 50, "http_server_error"),
                 log("order-service", t, rid, None, 50, "downstream_error", downstream="user-service"),
                 log("order-service", t, rid, 502, 50, "http_server_error"),
                 log("api-gateway", t, rid, 502, 50, "http_server_error")]
    for i in range(12):
        t = T0 + timedelta(seconds=5 + i)   # user errors start first, as in the live run
        rid = f"n{i}"
        logs += [log("notification-service", t, rid, 200, 30, "http_request", rt=2600),
                 log("api-gateway", t, rid, 200, 30, "http_request", rt=2610)]
    notif = anomaly("notification-service", contributing_features={"latency_p95_ms": 62.0},
                    baseline={"latency_p95_ms": 3.0}, observed={"latency_p95_ms": 2600.0})
    gateway = anomaly("api-gateway", contributing_features={"server_error_rate": 11.0, "latency_p99_ms": 41.0})
    incident = {"anomalies": [notif, gateway], "affected_services": ["notification-service", "api-gateway"]}
    an = RCAAnalyzer(FakeES(logs), graph(), settings.rca)

    blind = an.analyze(incident, now=T0)
    assert blind["best_candidate"] == "user-service"          # the defect being guarded against

    result = an.analyze(incident, now=T0, concurrent=[{"incident_id": "INC-U", "affected_services": ["user-service"]}])
    assert "user-service" not in result["candidates"]
    assert result["probable_source"] == "notification-service", result["hypotheses"]
    assert any(e["type"] == "concurrent_incidents" for e in result["evidence"])


def test_redeploy_of_previously_seen_faulty_version_is_still_a_release():
    """Live Phase 5 faulty_release reps 4-5: 2.0.0-faulty had already run (and been
    rolled back) earlier; deploying it again over 1.0.0 is still a version change."""
    starts = [
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(hours=2)), "version": "1.0.0", "pod": "p1"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(minutes=20)), "version": "2.0.0-faulty", "pod": "p2"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(minutes=18)), "version": "1.0.0", "pod": "p3"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(seconds=40)), "version": "2.0.0-faulty", "pod": "p4"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(seconds=30)), "version": "2.0.0-faulty", "pod": "p5"},
    ]
    an = RCAAnalyzer(FakeES(payment_500_logs(), starts), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("payment-service"), anomaly("order-service")]}, now=T0)
    assert result["category"] == "bad_release" and result["suggested_action_class"] == "rollback"
    dep = next(e for e in result["evidence"] if e["type"] == "recent_deploy")
    assert dep["previous_versions"] == ["1.0.0"] and dep["pods_started"] == 2


def test_restore_after_onset_is_not_blamed_as_a_release():
    """A deploy that starts after the failure began (e.g. an operator restoring
    1.0.0) cannot be its cause and must not trigger a rollback."""
    starts = [
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(hours=2)), "version": "1.0.0", "pod": "p1"},
        {"service": "payment-service", "timestamp": iso(T0 + timedelta(seconds=50)), "version": "2.0.0", "pod": "p2"},
    ]
    an = RCAAnalyzer(FakeES(payment_500_logs(), starts), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("payment-service"), anomaly("order-service")]}, now=T0)
    assert result["category"] != "bad_release" and result["suggested_action_class"] != "rollback"


def test_restore_to_known_good_version_is_not_a_bad_release():
    """Live Phase 5 (INC-0010/0016 family): 1.0.0 restored after a faulty release;
    a later, unrelated failure must not be blamed on the restore (a rollback would
    go back to the faulty version)."""
    starts = [
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(hours=2)), "version": "1.0.0", "pod": "p1"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(minutes=8)), "version": "2.0.0-faulty", "pod": "p2"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(minutes=5)), "version": "1.0.0", "pod": "p3"},
    ]
    track = {"1.0.0": {"requests": 915, "server_errors": 0}, "2.0.0-faulty": {"requests": 300, "server_errors": 180}}
    an = RCAAnalyzer(FakeES(payment_500_logs(), starts, track), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("payment-service"), anomaly("order-service")]}, now=T0)
    assert result["probable_source"] == "payment-service"
    assert result["category"] != "bad_release" and result["suggested_action_class"] != "rollback"
    dep = next(e for e in result["evidence"] if e["type"] == "recent_deploy")
    assert dep["version_changed"] and dep["known_good_version"] and not dep["release_suspect"]


def test_redeploy_of_known_bad_version_is_still_suspect():
    starts = [
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(hours=2)), "version": "1.0.0", "pod": "p1"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(minutes=8)), "version": "2.0.0-faulty", "pod": "p2"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(minutes=6)), "version": "1.0.0", "pod": "p3"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(seconds=20)), "version": "2.0.0-faulty", "pod": "p4"},
    ]
    track = {"1.0.0": {"requests": 915, "server_errors": 0}, "2.0.0-faulty": {"requests": 300, "server_errors": 180}}
    an = RCAAnalyzer(FakeES(payment_500_logs(), starts, track), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("payment-service"), anomaly("order-service")]}, now=T0)
    assert result["category"] == "bad_release" and result["action_target"]["version"] == "2.0.0-faulty"


def test_single_failing_pod_with_same_version_peer_is_a_replica_problem_not_a_release():
    """Live INC-0016: a brand-new version, but only one of its two pods fails."""
    starts = [
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(hours=2)), "version": "1.0.0", "pod": "p-old"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(minutes=3)), "version": "3.0.0", "pod": "payment-service-a"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(minutes=3)), "version": "3.0.0", "pod": "payment-service-b"},
    ]
    pods = {"payment-service-a": {"requests": 20, "server_errors": 20}, "payment-service-b": {"requests": 20, "server_errors": 0}}
    an = RCAAnalyzer(FakeES(payment_500_logs(), starts), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("payment-service", supporting_data={"pods": pods})]}, now=T0)
    assert result["category"] == "unhealthy_replica" and result["action_target"]["pod"] == "payment-service-a"


def test_new_failing_pod_with_healthy_old_version_peer_is_still_a_release():
    """Mid rolling update: the new-version pod fails, the old-version pod is fine."""
    starts = [
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(hours=2)), "version": "1.0.0", "pod": "payment-service-b"},
        {"service": "payment-service", "timestamp": iso(T0 - timedelta(seconds=30)), "version": "2.0.0", "pod": "payment-service-a"},
    ]
    pods = {"payment-service-a": {"requests": 20, "server_errors": 20}, "payment-service-b": {"requests": 20, "server_errors": 0}}
    an = RCAAnalyzer(FakeES(payment_500_logs(), starts), graph(), settings.rca)
    result = an.analyze({"anomalies": [anomaly("payment-service", supporting_data={"pods": pods})]}, now=T0)
    assert result["category"] == "bad_release"


def test_escalated_incident_absorbs_continuing_symptoms(tmp_path):
    """Live INC-0014/0015: after a failed rollback was escalated, the still-failing
    service opened a new incident that automation could act on again (only the
    cooldown prevented a second rollback). Continuing symptoms belong to the
    escalated incident."""
    store, mgr = _stub_manager(tmp_path)
    mgr.process([anomaly("payment-service"), anomaly("order-service"), anomaly("api-gateway")], now=T0 + timedelta(seconds=30))
    (iid,) = [i["incident_id"] for i in store.list()]
    inc, err = mgr.update_status(iid, "escalated", actor="remediation-engine")
    assert err is None
    later = [anomaly(s, 30) for s in ("payment-service", "order-service", "api-gateway")]
    mgr.process(later, now=T0 + timedelta(seconds=60))
    assert len(store.list()) == 1
    inc = store.list()[0]
    assert inc["status"] == "escalated" and inc["anomaly_count"] == 6
    # a new failure long after the escalated incident went quiet is a new incident
    mgr.process([anomaly("payment-service", 900)], now=T0 + timedelta(seconds=930))
    assert len(store.list()) == 2

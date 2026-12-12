from app.verifier import Verifier, incident_baselines

CFG = {"stabilization_seconds": 0, "measurement_window_seconds": 30, "max_measurement_attempts": 3,
       "min_requests": 3, "max_error_rate": 0.05, "latency_factor": 2.0, "latency_floor_ms": 1000}


class Actions:
    def __init__(self, ready=True):
        self.ready = ready

    def wait_for_rollout(self, name, timeout):
        return self.ready, {"ready": 2 if self.ready else 1, "replicas": 2}


class Health:
    def __init__(self, series):
        self.series = series

    def service_health(self, service, window):
        return dict(self.series[service].pop(0))


INC = {"anomalies": [{"service": "payment-service", "baseline": {"server_error_rate": 0.0, "latency_p95_ms": 90}}]}


def test_baselines_extracted():
    assert incident_baselines(INC)["payment-service"] == {"error_rate": 0.0, "p95_ms": 90}


def test_resolved_when_signals_return_to_baseline():
    h = Health({"payment-service": [{"requests": 20, "error_rate": 0.0, "p95_ms": 120}]})
    r = Verifier(Actions(), h, CFG, sleep=lambda s: None).verify("payment-service", INC, ["payment-service"])
    assert r["outcome"] == "resolved"


def test_failed_when_errors_persist():
    bad = {"requests": 20, "error_rate": 0.6, "p95_ms": 120}
    h = Health({"payment-service": [bad, bad, bad]})
    r = Verifier(Actions(), h, CFG, sleep=lambda s: None).verify("payment-service", INC, ["payment-service"])
    assert r["outcome"] == "failed" and len(r["checks"]) == 2


def test_failed_when_rollout_not_ready():
    r = Verifier(Actions(ready=False), Health({}), CFG, sleep=lambda s: None).verify("payment-service", INC, ["payment-service"])
    assert r["outcome"] == "failed" and "rollout" in r["reason"]


def test_waits_for_traffic_before_deciding():
    h = Health({"payment-service": [{"requests": 1, "error_rate": 0.0, "p95_ms": 50},
                                    {"requests": 15, "error_rate": 0.0, "p95_ms": 100}]})
    r = Verifier(Actions(), h, CFG, sleep=lambda s: None).verify("payment-service", INC, ["payment-service"])
    assert r["outcome"] == "resolved" and len(r["checks"]) == 2

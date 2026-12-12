import random

from app.config import settings
from app.detectors.baselines import EWMADetector, MADDetector, RateOfChangeDetector, ThresholdDetector, ZScoreDetector
from app.detectors.engine import DetectionEngine


def normal_features(rng, **overrides):
    f = {
        "request_count": rng.randint(20, 30), "request_rate": 1.6,
        "server_error_rate": 0.0, "server_error_count": 0, "error_log_count": 0,
        "latency_p95_ms": rng.uniform(80, 110), "latency_p99_ms": rng.uniform(100, 140),
        "timeout_count": 0, "downstream_error_count": 0, "db_error_count": 0,
        "cpu_cores": rng.uniform(0.01, 0.02), "memory_mb": rng.uniform(40, 42),
        "new_template_count": 0, "server_error_rate_delta": 0.0, "latency_p95_ms_delta": 0.0,
    }
    f.update(overrides)
    return f


def rec(service, i, features):
    return {"service": service, "window_start": f"2026-01-01T00:{i // 4:02d}:{(i % 4) * 15:02d}+00:00",
            "window_end": f"2026-01-01T00:{i // 4:02d}:{(i % 4) * 15:02d}+00:00", "features": features, "context": {}}


def test_single_detectors_fire_on_spike_only():
    history = [100 + (i % 5) for i in range(30)]
    for det in (ZScoreDetector(), MADDetector(), EWMADetector()):
        assert not det.vote("latency_p95_ms", 103, history, 40).fired
        assert det.vote("latency_p95_ms", 900, history, 40).fired
    roc = RateOfChangeDetector()
    assert roc.vote("latency_p95_ms", 900, history, 40, previous=101).fired
    assert ThresholdDetector({"server_error_rate": 0.2}).vote("server_error_rate", 0.5).fired


def test_std_floor_prevents_single_error_alarm():
    # constant zero baseline: one stray error must not be an "infinite" z-score
    vote = ZScoreDetector().vote("server_error_rate", 0.04, [0.0] * 30, 0.03)
    assert not vote.fired


def test_engine_no_false_positives_on_normal_traffic_and_detects_burst():
    rng = random.Random(7)
    engine = DetectionEngine(settings.detection)
    anomalies = 0
    for i in range(60):
        _, ev = engine.process([rec("payment-service", i, normal_features(rng))])
        anomalies += len(ev)
    assert anomalies == 0

    burst = normal_features(rng, server_error_rate=0.6, server_error_count=15, error_log_count=30,
                            server_error_rate_delta=0.6)
    results, events = engine.process([rec("payment-service", 60, burst)])
    assert events, results
    event = events[0]
    assert event["service"] == "payment-service"
    assert "threshold" in event["detectors"] and len(event["detectors"]) >= 2
    assert "server_error_rate" in event["contributing_features"]
    assert event["observed"]["server_error_rate"] == 0.6
    # persistence raises severity
    _, events2 = engine.process([rec("payment-service", 61, burst)])
    assert events2[0]["consecutive_windows"] == 2
    order = ["low", "medium", "high", "critical"]
    assert order.index(events2[0]["severity"]) >= order.index(event["severity"])


def test_min_count_noise_control():
    rng = random.Random(3)
    engine = DetectionEngine(settings.detection)
    for i in range(40):
        engine.process([rec("user-service", i, normal_features(rng))])
    # 1 error out of 2 requests = 50 % but below the minimum request count
    tiny = normal_features(rng, request_count=2, server_error_rate=0.5, server_error_count=1, error_log_count=1)
    _, events = engine.process([rec("user-service", 40, tiny)])
    assert events == []


def test_anomalous_windows_do_not_pollute_baseline():
    rng = random.Random(5)
    engine = DetectionEngine(settings.detection)
    for i in range(40):
        engine.process([rec("payment-service", i, normal_features(rng))])
    slow = normal_features(rng, latency_p95_ms=1800, latency_p99_ms=2500, latency_p95_ms_delta=1700)
    for i in range(40, 46):
        _, events = engine.process([rec("payment-service", i, slow)])
    assert events, "sustained latency must stay anomalous (baseline not polluted)"

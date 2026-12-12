from datetime import datetime, timedelta, timezone

from app.stall_guard import StallGuard

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def test_overlap_includes_grace_after_freeze():
    g = StallGuard(threshold_seconds=5, grace_seconds=20)
    g.record(T0, T0 + timedelta(seconds=60))
    w = lambda a, b: g.overlapping(T0 + timedelta(seconds=a), T0 + timedelta(seconds=b))
    assert w(-30, -15) == []           # before the freeze
    assert w(30, 45)                    # during
    assert w(65, 80)                    # burst right after (grace)
    assert w(90, 105) == []             # well after


def test_engine_skips_windows_during_freeze(tmp_path, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main.StallGuard, "start", lambda self: self)
    engine = main.AIOpsEngine(data_dir=tmp_path, es_writer=False)

    def fake_build(start, end):
        return [{"service": "payment-service", "window_start": start.isoformat(), "window_end": end.isoformat(),
                 "features": {"request_count": 500, "server_error_rate": 1.0}}]
    monkeypatch.setattr(engine.pipeline, "build", fake_build)
    called = []
    monkeypatch.setattr(engine.detector, "process", lambda records: called.append(1) or ([], []))

    engine.stall_guard.record(T0, T0 + timedelta(seconds=90))
    records, events = engine.process_window(T0 + timedelta(seconds=30), T0 + timedelta(seconds=45))
    assert events == [] and not called
    assert records[0]["detection"]["skipped"] == "host_stall"
    assert engine.status()["windows_skipped_host_stall"] == 1

    engine.process_window(T0 + timedelta(seconds=300), T0 + timedelta(seconds=315))
    assert called == [1]               # normal windows are judged as usual

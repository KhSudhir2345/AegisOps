#!/usr/bin/env python3
"""
Score Phase 4 RCA on one or more labelled runs.

  venv/bin/python evaluation/evaluate_rca.py evaluation/runs/phase3-main evaluation/runs/rca-...

Per scenario: correct probable source out of N runs, uncertainty handling,
separate incidents for unrelated failures, and timing (fault start -> first
anomaly -> incident creation).
"""

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

DEFAULT_EXPECT = {
    "payment_http_500": {"source": "payment-service"},
    "payment_latency": {"source": "payment-service"},
    "product_db_failure": {"source": "product-service"},
}


def ts(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def reanalyzer():
    """Current RCA analyzer (re-runs evidence collection against Elasticsearch)."""
    os.environ.setdefault("ELASTICSEARCH_URL", "http://localhost:9200")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.collectors.elasticsearch_collector import ElasticsearchCollector
    from app.config import settings
    from app.rca.analyzer import RCAAnalyzer
    from app.rca.dependency_graph import DependencyGraph
    graph = DependencyGraph(settings.dependencies, settings.SERVICES)
    return RCAAnalyzer(ElasticsearchCollector(), graph, settings.rca, settings.detection.get("thresholds"))


def load_stalls(run_dir, meta):
    """Host (VM) freezes during the run: own heartbeat monitor + kernel RCU stall reports."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    from stall_monitor import kernel_stalls
    stalls = json.loads((run_dir / "stalls.json").read_text()) if (run_dir / "stalls.json").exists() else []
    try:
        stalls += kernel_stalls(ts(meta["started_at"]), ts(meta.get("finished_at") or meta["started_at"]) + timedelta(hours=2))
    except Exception:
        pass
    stalls += engine_log_gaps(run_dir / "engine.log")
    return [(ts(s["start"]), ts(s["end"])) for s in stalls if s["seconds"] >= MIN_STALL_SECONDS]


def engine_log_gaps(path, max_gap=25):
    """The engine logs every 15 s window; a longer silence means the VM was frozen."""
    if not path.exists():
        return []
    stamps = []
    for line in path.read_text().splitlines():
        if " INFO aiops: window " in line:
            stamps.append(datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S,%f").replace(tzinfo=timezone.utc))
    return [{"start": a.isoformat(), "end": b.isoformat(), "seconds": (b - a).total_seconds() - 15}
            for a, b in zip(stamps, stamps[1:]) if (b - a).total_seconds() > max_gap]


MIN_STALL_SECONDS = 5


def score_run(run_dir, analyzer=None, incidents_name=None):
    meta = json.loads((run_dir / "labels.json").read_text())
    stalls = load_stalls(run_dir, meta)
    incidents_file = run_dir / incidents_name if incidents_name else next(
        p for p in run_dir.glob("incidents_*.json") if p.name != "incidents_replay.json")
    incidents = list(json.loads(incidents_file.read_text())["incidents"].values())
    if analyzer:
        for incident in incidents:
            settle = ts(incident["created_at"]) + timedelta(seconds=60)
            incident.update(analyzer.analyze(incident, now=settle))
    rows = []
    for label in meta["labels"]:
        expect = label.get("expect") or DEFAULT_EXPECT.get(label["scenario"], {})
        start, end = ts(label["start"]), ts(label["end"])
        related = [i for i in incidents if start - timedelta(seconds=5) <= ts(i["created_at"]) <= end + timedelta(seconds=60)]
        related.sort(key=lambda i: -i.get("anomaly_count", 0))
        main = related[0] if related else None
        row = {"run": run_dir.name, "scenario": label["scenario"], "rep": label.get("rep"),
               "incidents": [i["incident_id"] for i in related],
               "probable_source": main.get("probable_source") if main else None,
               "best_candidate": main.get("best_candidate") if main else None,
               "confidence": main.get("confidence") if main else None,
               "category": main.get("category") if main else None,
               "affected": main.get("affected_services") if main else None}
        checks = []
        if not main:
            checks.append(("incident created", False))
        if main and "source" in expect:
            checks.append((f"source == {expect['source']}", main.get("probable_source") == expect["source"]))
        if "not_blamed" in expect:
            blamed = {i.get("probable_source") for i in related}
            checks.append((f"not blamed {expect['not_blamed']}", not (blamed & set(expect["not_blamed"]))))
        if main and expect.get("uncertain"):
            checks.append(("reported uncertain", main.get("probable_source") is None))
        if "separate_incidents" in expect:
            # Each unrelated fault must get its own incident naming it as the source.
            # "Uncertain" is acceptable only when the faults were merged into one incident.
            svcs = expect["separate_incidents"]
            named = {svc: [i for i in related if i.get("probable_source") == svc] for svc in svcs}
            ids = {i["incident_id"] for svc in svcs for i in named[svc][:1]}
            separated = all(named[svc] for svc in svcs) and len(ids) == len(svcs)
            merged = [i for i in related if set(svcs) <= set(i["affected_services"])]
            ok = separated or any(i.get("probable_source") is None for i in merged)
            checks.append(("separate incidents, each naming its own source (or merged and uncertain)", ok))
            row["incident_sources"] = {i["incident_id"]: i.get("probable_source") for i in related}
        # No incident opened during the experiment may blame a service without a fault.
        faulted = set(label.get("faults") or {})
        if faulted:
            wrong = {i["incident_id"]: i.get("probable_source") for i in related
                     if i.get("probable_source") and i["probable_source"] not in faulted}
            checks.append((f"no wrong blame (only {sorted(faulted)} or uncertain)", not wrong))
            if wrong:
                row["wrong_blame"] = wrong
        if main:
            first_anomaly = min(ts(a["window_end"]) for a in main["anomalies"])
            row["fault_to_incident_s"] = round((ts(main["created_at"]) - start).total_seconds(), 1)
            row["first_anomaly_window_to_incident_s"] = round((ts(main["created_at"]) - first_anomaly).total_seconds(), 1)
        # a VM freeze around the experiment makes it unrepresentative -> invalid, re-run it
        lo, hi = start - timedelta(seconds=60), end + timedelta(seconds=60)
        row["invalid_host_stall"] = any(s0 < hi and s1 > lo for s0, s1 in stalls)
        row["checks"] = {name: ok for name, ok in checks}
        row["passed"] = all(ok for _, ok in checks) if checks else False
        rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("runs", nargs="+")
    parser.add_argument("--reanalyze", action="store_true",
                        help="re-run the current RCA analyzer on the recorded incidents")
    parser.add_argument("--incidents", help="incident file name inside the run (e.g. incidents_replay.json)")
    args = parser.parse_args()
    analyzer = reanalyzer() if args.reanalyze else None
    rows = []
    for arg in args.runs:
        rows += score_run(Path(arg), analyzer, args.incidents)
    by_scenario = defaultdict(list)
    for r in rows:
        by_scenario[r["scenario"]].append(r)
    lines = ["# Phase 4 RCA evaluation", "",
             "Runs overlapping a host (VM) freeze are excluded as invalid and listed separately.", "",
             "| scenario | valid runs | passed | probable sources (per run) | median confidence | median fault->incident (s) | invalid (host stall) |",
             "|---|---|---|---|---|---|---|"]
    invalid = {name: sum(r["invalid_host_stall"] for r in items) for name, items in by_scenario.items()}
    by_scenario = {name: [r for r in items if not r["invalid_host_stall"]] for name, items in by_scenario.items()}
    for name, items in by_scenario.items():
        confs = [r["confidence"] for r in items if r["confidence"] is not None]
        delays = [r["fault_to_incident_s"] for r in items if r.get("fault_to_incident_s") is not None]
        sources = ", ".join(
            "+".join(str(v or "uncertain") for v in r["incident_sources"].values()) if r.get("incident_sources")
            else str(r["probable_source"] or "uncertain") for r in items)
        lines.append(f"| {name} | {len(items)} | {sum(r['passed'] for r in items)}/{len(items)} | {sources} | "
                     f"{round(median(confs), 2) if confs else '-'} | {round(median(delays), 1) if delays else '-'} | {invalid[name]} |")
    valid = [r for r in rows if not r["invalid_host_stall"]]
    lines += ["", f"Overall: {sum(r['passed'] for r in valid)}/{len(valid)} valid scenario runs passed "
                  f"({len(rows) - len(valid)} invalid because of host stalls).", ""]
    out = "\n".join(lines)
    print(out)
    target = Path(args.runs[0])
    suffix = "_reanalyzed" if args.reanalyze else ("_replay" if args.incidents else "")
    (target / f"rca_evaluation{suffix}.md").write_text(out)
    (target / f"rca_evaluation{suffix}.json").write_text(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()

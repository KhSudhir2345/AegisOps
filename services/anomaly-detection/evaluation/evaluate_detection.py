#!/usr/bin/env python3
"""
Score detectors on a labelled run (Phase 3 evaluation table).

  venv/bin/python evaluation/evaluate_detection.py evaluation/runs/<run-id> [--replay]

For every detector (zscore, mad, ewma, roc, threshold, iforest) and the
ensemble it reports, per scenario:
  * recall           injected faults detected on the faulty service / runs
  * detection delay  fault start -> detection (window end + ingestion delay;
                     the live ensemble uses its real detection timestamp)
and overall:
  * false positives per hour   firings (any service) outside fault periods
  * precision                  firing windows overlapping a fault period /
                               all firing windows

--replay recomputes detection from the stored features with the CURRENT
config (to tune detectors without collecting new data). Without it the
votes recorded live are scored.
"""

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean, median

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

DETECTORS = ["zscore", "mad", "ewma", "roc", "threshold", "iforest", "ensemble"]
GRACE_AFTER = 45     # seconds after a fault ends that still count as fault-related


def ts(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def load_jsonl(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def replay(windows):
    from app.config import settings
    from app.detectors.engine import DetectionEngine
    engine = DetectionEngine(settings.detection)
    out = []
    for record in windows:
        result, _ = engine.evaluate_service(record)
        r = dict(record)
        r["detection"] = result
        out.append(r)
    return out


def evaluate(run_dir, do_replay=False):
    meta = json.loads((run_dir / "labels.json").read_text())
    windows = load_jsonl(next(run_dir.glob("windows_*.jsonl")))
    anomalies = load_jsonl(next(run_dir.glob("anomalies_*.jsonl"), run_dir / "none"))
    delay_s = meta.get("ingestion_delay_seconds", 8)
    labels = meta["labels"]
    if do_replay:
        windows = replay(windows)

    eval_start = ts(meta["evaluation_started_at"])
    eval_end = ts(meta.get("finished_at") or windows[-1]["window_end"])
    periods = [(ts(l["start"]), ts(l["end"]) + timedelta(seconds=GRACE_AFTER)) for l in labels]

    def in_fault(start, end):
        return any(start < p_end and end > p_start for p_start, p_end in periods)

    scored = [w for w in windows if ts(w["window_start"]) >= eval_start and ts(w["window_end"]) <= eval_end]

    def fired(w, detector):
        d = w.get("detection") or {}
        if detector == "ensemble":
            return bool(d.get("anomalous"))
        return detector in (d.get("detectors_fired") or [])

    fault_seconds = sum((min(e, eval_end) - max(s, eval_start)).total_seconds() for s, e in periods)
    normal_hours = max((eval_end - eval_start).total_seconds() - fault_seconds, 1) / 3600

    table = {}
    for detector in DETECTORS:
        per_scenario = defaultdict(lambda: {"runs": 0, "detected": 0, "delays": []})
        for label in labels:
            start, end = ts(label["start"]), ts(label["end"]) + timedelta(seconds=GRACE_AFTER)
            hits = [w for w in scored if w["service"] == label["service"] and fired(w, detector)
                    and ts(w["window_end"]) > start and ts(w["window_start"]) < end]
            stats = per_scenario[label["scenario"]]
            stats["runs"] += 1
            if hits:
                stats["detected"] += 1
                first = min(hits, key=lambda w: w["window_end"])
                detected_at = ts(first["window_end"]) + timedelta(seconds=delay_s)
                if detector == "ensemble" and not do_replay:
                    live = [a for a in anomalies if a["service"] == label["service"]
                            and a["window_end"] == first["window_end"] and a.get("detected_at")]
                    if live:
                        detected_at = ts(live[0]["detected_at"])
                stats["delays"].append(round((detected_at - start).total_seconds(), 1))

        firing = [w for w in scored if fired(w, detector)]
        fp = [w for w in firing if not in_fault(ts(w["window_start"]), ts(w["window_end"]))]
        tp_windows = len(firing) - len(fp)
        total_runs = sum(s["runs"] for s in per_scenario.values())
        total_detected = sum(s["detected"] for s in per_scenario.values())
        table[detector] = {
            "scenarios": {
                name: {
                    "runs": s["runs"],
                    "detected": s["detected"],
                    "recall": round(s["detected"] / s["runs"], 2) if s["runs"] else None,
                    "mean_delay_s": round(mean(s["delays"]), 1) if s["delays"] else None,
                    "median_delay_s": round(median(s["delays"]), 1) if s["delays"] else None,
                    "delays_s": s["delays"],
                } for name, s in per_scenario.items()
            },
            "recall": round(total_detected / total_runs, 3) if total_runs else None,
            "false_positive_windows": len(fp),
            "false_positives_per_hour": round(len(fp) / normal_hours, 2),
            "precision": round(tp_windows / len(firing), 3) if firing else None,
            "false_positive_examples": [f"{w['service']}@{w['window_end']}" for w in fp[:5]],
        }

    return {
        "run_id": meta.get("run_id"),
        "replayed_with_current_config": do_replay,
        "evaluation_window": [eval_start.isoformat(), eval_end.isoformat()],
        "normal_hours": round(normal_hours, 3),
        "labels": len(labels),
        "window_seconds": meta.get("window_seconds"),
        "ingestion_delay_seconds": delay_s,
        "detectors": table,
    }


def markdown(report):
    scenarios = sorted({s for d in report["detectors"].values() for s in d["scenarios"]})
    lines = [f"# Phase 3 detection evaluation - run `{report['run_id']}`", "",
             f"- labelled fault injections: {report['labels']} "
             f"({len(scenarios)} scenarios); healthy time scored: {report['normal_hours']} h",
             f"- window {report['window_seconds']} s, ingestion delay {report['ingestion_delay_seconds']} s; "
             f"delay = fault start -> anomaly emitted", ""]
    header = "| detector | " + " | ".join(f"{s} recall | {s} median delay (s)" for s in scenarios) + \
             " | overall recall | precision | FP / hour |"
    lines += [header, "|" + "---|" * (header.count("|") - 1)]
    for name, d in report["detectors"].items():
        cells = []
        for s in scenarios:
            sc = d["scenarios"].get(s, {})
            cells += [f"{sc.get('detected', 0)}/{sc.get('runs', 0)}", str(sc.get("median_delay_s", "-"))]
        lines.append(f"| {name} | " + " | ".join(cells) +
                     f" | {d['recall']} | {d['precision']} | {d['false_positives_per_hour']} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run_dir")
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    run_dir = Path(args.run_dir)
    report = evaluate(run_dir, args.replay)
    suffix = "_replay" if args.replay else ""
    (run_dir / f"evaluation{suffix}.json").write_text(json.dumps(report, indent=2))
    md = markdown(report)
    (run_dir / f"evaluation{suffix}.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()

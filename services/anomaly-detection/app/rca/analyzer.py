"""
Probable root cause analysis (Phase 4.3 evidence collectors + 4.4 ranking).

Evidence collectors (each returns structured, timestamped evidence):
  earliest_onset      first symptom time per affected service
  error_category      own errors vs errors propagated from a dependency
  trace_origin        request-ID call chains -> deepest failing service
  deployment          service_started events -> version change / restart
  replica_comparison  failures concentrated on one pod vs healthy peers
  resource            CPU / memory pressure on the service

Ranking uses explainable additive points (weights in config/aiops.yaml),
normalised to a confidence. Below rca.min_confidence the incident is
reported as "unknown - needs investigation" instead of naming a source.
Confirmed facts (observations) are kept separate from hypotheses (inference).
"""

import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

ACCESS_EVENTS = {"http_request", "http_client_error", "http_server_error"}
PROPAGATED_EVENTS = {"downstream_error", "downstream_timeout", "downstream_unreachable"}
OWN_ERROR_EVENTS = {"internal_error", "db_connection_error", "timeout"}


def parse_ts(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def fmt(ts):
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z" if ts else None


class RCAAnalyzer:

    def __init__(self, es_collector, graph, config, thresholds=None):
        self.es = es_collector
        self.graph = graph
        self.cfg = config
        self.w = config.get("weights", {})
        self.thresholds = thresholds or {}

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _limit(slow_ms, service):
        """slow_ms is a number or {service: ms, "_default": ms}."""
        if isinstance(slow_ms, dict):
            return slow_ms.get(service, slow_ms["_default"])
        return slow_ms

    @staticmethod
    def _is_error(entry):
        status = entry.get("status_code")
        return (isinstance(status, int) and status >= 500) or (entry.get("level_num") or 0) >= 50

    def _is_problem(self, entry, slow_ms):
        if self._is_error(entry):
            return True
        rt = entry.get("response_time")
        return entry.get("event_type") in ACCESS_EVENTS and rt is not None and \
            float(rt) >= self._limit(slow_ms, entry.get("service"))

    def _symptom_time(self, entry, slow_ms):
        """When did this log become a symptom? Slow requests: start + slow_ms."""
        ts = parse_ts(entry["timestamp"])
        status = entry.get("status_code")
        rt = entry.get("response_time")
        is_error = (isinstance(status, int) and status >= 500) or (entry.get("level_num") or 0) >= 50
        if not is_error and rt is not None:
            return ts - timedelta(milliseconds=float(rt)) + timedelta(milliseconds=self._limit(slow_ms, entry.get("service")))
        return ts

    # ------------------------------------------------------------------
    # collectors
    # ------------------------------------------------------------------

    def collect_onsets(self, problem_logs, anomalies, candidates, slow_ms):
        onsets = {}
        by_service = defaultdict(list)
        for entry in problem_logs:
            if entry["service"] in candidates and self._is_problem(entry, slow_ms):
                by_service[entry["service"]].append(self._symptom_time(entry, slow_ms))

        for service in candidates:
            times = sorted(by_service.get(service, []))
            onset = None
            # First symptom that starts a cluster (>= 2 more within 10 s): ignores stray errors.
            for i, t in enumerate(times):
                if len([x for x in times[i + 1:i + 6] if (x - t).total_seconds() <= 10]) >= 2:
                    onset = t
                    break
            if onset is None and times:
                onset = times[0]
            source, rank_time = "logs", onset
            windows = [(parse_ts(a["window_start"]), parse_ts(a["window_end"]))
                       for a in anomalies if a["service"] == service]
            if onset is None and windows:
                # Only known to lie inside the first anomalous window: the window
                # start is a lower bound, not a timestamp. Rank by the window end
                # so it beats a log-derived onset only when provably earlier.
                onset, rank_time = min(windows)
                source = "anomaly_window"
            if onset:
                onsets[service] = {"time": onset, "rank_time": rank_time, "source": source}
        return onsets

    def collect_categories(self, problem_logs, candidates):
        categories = {}
        for service in candidates:
            entries = [e for e in problem_logs if e["service"] == service]
            own = Counter()
            propagated = Counter()
            server_errors = 0
            for e in entries:
                et = e.get("event_type")
                status = e.get("status_code")
                if et in ACCESS_EVENTS and isinstance(status, int) and status >= 500:
                    server_errors += 1
                if (e.get("level_num") or 0) < 50 and et not in PROPAGATED_EVENTS:
                    continue
                if et in PROPAGATED_EVENTS:
                    propagated[(et, e.get("downstream_service") or "unknown")] += 1
                elif et in OWN_ERROR_EVENTS:
                    own[et] += 1
            slow = sum(1 for e in entries if e.get("event_type") in ACCESS_EVENTS
                       and not (isinstance(e.get("status_code"), int) and e["status_code"] >= 500)
                       and e.get("response_time") is not None)
            categories[service] = {
                "server_errors": server_errors,
                "slow_requests": slow,
                "own_errors": dict(own),
                "propagated_errors": {f"{et}->{target}": n for (et, target), n in propagated.items()},
                "propagated_total": sum(propagated.values()),
                "own_total": sum(own.values()),
            }
        return categories

    def collect_traces(self, problem_logs, candidates, sample_size, slow_ms, foreign=None):
        failed_ids = []
        seen = set()
        # Prefer request IDs that failed at the entry point (whole call chain).
        ordered = sorted(problem_logs, key=lambda e: self.graph.depth(e["service"]))
        for e in ordered:
            rid = e.get("request_id")
            if rid and rid not in seen and self._is_problem(e, slow_ms):
                seen.add(rid)
                failed_ids.append(rid)
            if len(failed_ids) >= sample_size:
                break
        if not failed_ids:
            return {"traced_requests": 0, "origins": {}, "propagated_by_service": {}, "examples": [],
                    "explained_by_concurrent": {}}

        try:
            trace_logs = self.es.fetch_logs_by_request_ids(failed_ids)
        except Exception as error:
            log.warning("Trace lookup failed: %s", error)
            return {"traced_requests": 0, "origins": {}, "propagated_by_service": {}, "examples": [],
                    "explained_by_concurrent": {}}

        by_request = defaultdict(list)
        for e in trace_logs:
            by_request[e["request_id"]].append(e)

        origins = Counter()
        propagated = Counter()
        failing_total = Counter()
        explained = Counter()
        examples = []
        for rid, entries in by_request.items():
            services = {e["service"] for e in entries}
            failing = {e["service"] for e in entries if self._is_problem(e, slow_ms)}
            # A dependency that timed out / was unreachable is failing even if it logged nothing.
            for e in entries:
                if e.get("event_type") in {"downstream_timeout", "downstream_unreachable"} and e.get("downstream_service"):
                    target = e["downstream_service"]
                    if target not in services or any(
                        x["service"] == target and self._is_problem(x, slow_ms) for x in entries
                    ):
                        failing.add(target)
            if not failing:
                continue
            roots = [s for s in failing
                     if not any(d in failing for d in self.graph.downstream_of(s, propagating_only=True))]
            if not roots:
                continue
            origin = max(roots, key=self.graph.depth)
            if foreign and origin in foreign:
                # This failure starts in a service owned by another, concurrent
                # incident: it is that incident's evidence, not this one's.
                explained[foreign[origin]] += 1
                continue
            origins[origin] += 1
            for s in failing:
                failing_total[s] += 1
                if s != origin:
                    propagated[s] += 1
            if len(examples) < 3:
                chain = sorted(services | failing, key=self.graph.depth)
                examples.append({"request_id": rid, "chain": chain, "failing": sorted(failing), "origin": origin})

        traced = sum(origins.values())
        return {
            "traced_requests": traced,
            "origins": dict(origins),
            "propagated_by_service": {s: round(propagated[s] / failing_total[s], 3) for s in failing_total},
            "examples": examples,
            "explained_by_concurrent": dict(explained),
        }

    def collect_deployments(self, candidates, onset, end):
        recent = self.cfg.get("recent_deploy_seconds", 600)
        try:
            events = self.es.fetch_events(["service_started"], onset - timedelta(hours=6),
                                          end, services=candidates)
        except Exception as error:
            log.warning("Deployment lookup failed: %s", error)
            return {}
        # A release can only cause a problem it precedes: pods log service_started
        # before serving traffic, so starts after onset (+ a small clock/ingestion
        # tolerance) are not considered (e.g. an operator's later restore).
        tolerance = self.cfg.get("deploy_after_onset_tolerance_seconds", 10)
        result = {}
        for service in candidates:
            starts = sorted((parse_ts(e["timestamp"]), e.get("version"), e.get("pod"))
                            for e in events if e["service"] == service)
            window_lo = onset - timedelta(seconds=recent)
            window_hi = onset + timedelta(seconds=tolerance)
            eligible = [s for s in starts if s[0] <= window_hi]
            if not eligible or eligible[-1][0] < window_lo:
                continue
            latest = eligible[-1]
            # The rollout of the current version = the trailing run of starts with
            # that version; the version before it is what was running until then.
            i = len(eligible) - 1
            while i > 0 and eligible[i - 1][1] == latest[1]:
                i -= 1
            change_time = eligible[i][0]
            previous = eligible[i - 1][1] if i > 0 else None
            # The version change itself must be recent (later pod restarts on the
            # same version do not make an old change recent).
            changed = previous is not None and previous != latest[1] and change_time >= window_lo
            record, known_good = None, False
            if changed:
                # Returning to a version with a healthy track record (e.g. restoring
                # or rolling back to it) is not a risky release.
                record, known_good = self.version_track_record(service, latest[1], onset - timedelta(hours=6),
                                                               change_time)
            result[service] = {
                "started_at": fmt(latest[0]),
                "version": latest[1],
                "pods_started": len([s for s in eligible[i:] if s[0] >= window_lo]),
                "previous_versions": [previous] if previous else [],
                "version_changed": changed,
                "changed_at": fmt(change_time) if changed else None,
                "new_versions": [latest[1]] if changed else [],
                "seconds_before_onset": round((onset - (change_time if changed else latest[0])).total_seconds(), 1),
                "version_track_record": record,
                "known_good_version": known_good,
                "release_suspect": changed and not known_good,
                "pod_versions": {pod: version for _, version, pod in starts if pod},
            }
        return result

    def version_track_record(self, service, version, start, end):
        """(record, known_good) of `version` before `end`: known good when it served
        enough business requests with a low server error rate."""
        try:
            record = self.es.version_track_record(service, start, end).get(version)
        except Exception as error:      # unknown -> treat the change as a suspect release
            log.warning("Version track record lookup failed: %s", error)
            return None, False
        if not record:
            return None, False
        rate = record["server_errors"] / record["requests"] if record["requests"] else 1.0
        known_good = (record["requests"] >= self.cfg.get("known_good_min_requests", 200)
                      and rate <= self.cfg.get("known_good_max_error_rate", 0.10))
        return {**record, "error_rate": round(rate, 3)}, known_good

    def collect_replicas(self, anomalies, candidates):
        result = {}
        for service in candidates:
            pods = defaultdict(lambda: {"requests": 0, "server_errors": 0})
            for a in anomalies:
                if a["service"] != service:
                    continue
                for pod, stats in (a.get("supporting_data", {}).get("pods") or {}).items():
                    pods[pod]["requests"] += stats.get("requests", 0)
                    pods[pod]["server_errors"] += stats.get("server_errors", 0)
            pods = {p: s for p, s in pods.items() if s["requests"] >= 3}
            if len(pods) < 2:
                continue
            rates = {p: s["server_errors"] / s["requests"] for p, s in pods.items()}
            worst = max(rates, key=rates.get)
            others = [r for p, r in rates.items() if p != worst]
            specific = rates[worst] >= 0.5 and max(others) <= 0.1
            result[service] = {
                "pods": {p: {**pods[p], "server_error_rate": round(rates[p], 3)} for p in pods},
                "replica_specific": specific,
                "suspect_pod": worst if specific else None,
            }
        return result

    def collect_resources(self, anomalies, candidates):
        cpu_limit = self.thresholds.get("cpu_cores", 0.8)
        result = {}
        for service in candidates:
            hits = []
            for a in anomalies:
                if a["service"] != service:
                    continue
                for feature in ("cpu_cores", "memory_mb"):
                    if feature in a.get("contributing_features", {}):
                        hits.append({"feature": feature, "observed": a["observed"].get(feature),
                                     "baseline": a["baseline"].get(feature), "window_end": a["window_end"]})
            cpu_values = [h["observed"] for h in hits if h["feature"] == "cpu_cores" and h["observed"] is not None]
            if hits:
                result[service] = {
                    "signals": hits[:5],
                    "max_cpu_cores": max(cpu_values) if cpu_values else None,
                    "cpu_saturated": bool(cpu_values) and max(cpu_values) >= cpu_limit,
                }
        return result

    def slow_threshold(self, anomalies):
        """
        Per-service 'slow request' limit: rca.slow_request_ms by default; for a
        service whose own p95 latency is anomalous, max(2 x its baseline p95,
        baseline + 250 ms, 300 ms). Background jitter in healthy services is
        therefore not mistaken for a latency symptom.
        """
        limits = {"_default": self.cfg.get("slow_request_ms", 2000)}
        for a in anomalies:
            base = (a.get("baseline") or {}).get("latency_p95_ms")
            if "latency_p95_ms" in a.get("contributing_features", {}) and base is not None:
                limit = min(limits["_default"], max(2 * base, base + 250, 300))
                limits[a["service"]] = min(limits.get(a["service"], limit), limit)
        return limits

    # ------------------------------------------------------------------
    # main entry point
    # ------------------------------------------------------------------

    def analyze(self, incident, now=None, concurrent=None):
        """concurrent: other active, overlapping incidents ({incident_id, affected_services})."""
        now = now or datetime.now(timezone.utc)
        anomalies = incident.get("anomalies", [])
        own_services = {a["service"] for a in anomalies} | set(incident.get("affected_services") or [])
        foreign = {}
        for other in concurrent or []:
            for svc in other["affected_services"]:
                if svc not in own_services:
                    foreign.setdefault(svc, other["incident_id"])
        slow_ms = self.slow_threshold(anomalies)
        lookback = self.cfg.get("lookback_seconds", 120)

        first = min(parse_ts(a["window_start"]) for a in anomalies)
        last = max(parse_ts(a["window_end"]) for a in anomalies)
        # Root cause = what started the incident: evidence is anchored on the
        # first anomalous window (anomalies attached much later do not shift it).
        horizon = timedelta(seconds=self.cfg.get("analysis_horizon_seconds", 180))
        start = first - timedelta(seconds=lookback)
        end = min(last, first + horizon) + timedelta(seconds=5)
        anomalies = [a for a in anomalies if parse_ts(a["window_start"]) <= first + horizon] or anomalies

        anomalous = sorted({a["service"] for a in anomalies})
        try:
            problem_logs = self.es.fetch_problem_logs(start, end, slow_ms=min(slow_ms.values()))
        except Exception as error:
            log.warning("Problem-log query failed: %s", error)
            problem_logs = []

        # Services with a cluster of errors that are connected to the anomalous ones
        # also take part (error clusters without their own anomaly event).
        problem_logs = [e for e in problem_logs if self._is_problem(e, slow_ms)]
        error_counts = Counter(e["service"] for e in problem_logs if self._is_error(e))
        min_errors = self.cfg.get("min_errors_for_candidate", 3)
        candidates = set(anomalous)
        for service, count in error_counts.items():
            if count >= min_errors and any(self.graph.connected(service, a) for a in anomalous):
                candidates.add(service)
        # Services owned by a concurrent incident are explained there: not candidates here.
        candidates = sorted(candidates - set(foreign))

        onsets = self.collect_onsets(problem_logs, anomalies, candidates, slow_ms)
        categories = self.collect_categories(problem_logs, candidates)
        traces = self.collect_traces(problem_logs, candidates, self.cfg.get("trace_sample_size", 60), slow_ms,
                                     foreign)
        onset_global = min((o["time"] for o in onsets.values()), default=first)
        deployments = self.collect_deployments(candidates, onset_global, end)
        replicas = self.collect_replicas(anomalies, candidates)
        resources = self.collect_resources(anomalies, candidates)

        failing = {s for s in candidates if error_counts.get(s, 0) >= min_errors or s in anomalous}
        # A dependency failing in a concurrent incident still explains its callers here.
        failing_dependency = failing | set(foreign)

        # ---------------- ranking ----------------
        scores = {s: 0.0 for s in candidates}
        reasons = defaultdict(list)
        evidence = []

        if onsets:
            ordered = sorted(onsets.items(), key=lambda kv: (kv[1]["rank_time"], kv[1]["time"]))
            t0 = ordered[0][1]["rank_time"]
            tie = self.cfg.get("onset_tie_seconds", 1.0)
            tied = [s for s, o in ordered if (o["rank_time"] - t0).total_seconds() <= tie]
            points = self.w.get("earliest_onset", 30) / (2 if len(tied) > 1 else 1)
            for s in tied:
                scores[s] += points
                reasons[s].append(f"earliest onset{' (tied)' if len(tied) > 1 else ''} at {fmt(onsets[s]['time'])} (+{points:g})")
            evidence.append({
                "type": "earliest_onset",
                "detail": ", ".join(f"{s}: {fmt(o['time'])} ({o['source']})" for s, o in ordered),
                "earliest": tied,
                "onsets": {s: fmt(o["time"]) for s, o in ordered},
            })

        if traces["traced_requests"]:
            for s, count in traces["origins"].items():
                if s not in scores:
                    scores[s] = 0.0
                    candidates.append(s)
                frac = count / traces["traced_requests"]
                points = round(self.w.get("trace_origin", 30) * frac, 1)
                scores[s] += points
                reasons[s].append(f"failure originates here in {count}/{traces['traced_requests']} traced requests (+{points:g})")
            evidence.append({
                "type": "trace_origin",
                "detail": f"{traces['traced_requests']} failed requests traced by request ID; origins: {traces['origins']}",
                **traces,
            })

        for s, dep in deployments.items():
            if dep["release_suspect"]:
                points = self.w.get("version_change", 20)
                text = (f"version {dep['version']} deployed at {dep['changed_at']} "
                        f"(previous {', '.join(dep['previous_versions']) or 'unknown'}), "
                        f"{dep['seconds_before_onset']:g}s before onset")
            elif dep["version_changed"]:
                points = self.w.get("restart_only", 5)
                rec = dep["version_track_record"]
                text = (f"returned to version {dep['version']} at {dep['changed_at']} (previous "
                        f"{', '.join(dep['previous_versions'])}); it has a healthy track record "
                        f"({rec['requests']} requests, {rec['error_rate']:.1%} server errors): a restore, not a new release")
            else:
                points = self.w.get("restart_only", 5)
                text = f"restarted at {dep['started_at']} with unchanged version {dep['version']}"
            scores[s] += points
            reasons[s].append(f"{text} (+{points:g})")
            evidence.append({"type": "recent_deploy", "service": s, "detail": text, **dep})

        # Dependencies a service's own anomalies name as the target of its downstream
        # errors (also over best-effort edges such as order -> notification).
        named_targets = defaultdict(set)
        for a in anomalies:
            for target, count in ((a.get("supporting_data") or {}).get("downstream_errors_by_target") or {}).items():
                if count:
                    named_targets[a["service"]].add(target)

        for s in candidates:
            downstream_failing = [d for d in self.graph.downstream_of(s, propagating_only=True) if d in failing_dependency]
            downstream_failing += [d for d in named_targets.get(s, ())
                                   if d in failing_dependency and d not in downstream_failing]
            if s in failing and not downstream_failing:
                points = self.w.get("leaf_service", 10)
                scores[s] += points
                reasons[s].append(f"no failing downstream dependency (+{points:g})")

        for s, res in resources.items():
            points = self.w.get("resource_pressure", 10)
            scores[s] += points
            reasons[s].append(f"resource pressure: {[h['feature'] for h in res['signals']][:3]} (+{points:g})")
            evidence.append({"type": "resource_pressure", "service": s,
                             "detail": f"max CPU {res['max_cpu_cores']} cores", **res})

        for s in candidates:
            cat = categories.get(s, {})
            trace_prop = traces["propagated_by_service"].get(s)
            total = cat.get("own_total", 0) + cat.get("propagated_total", 0)
            log_prop = cat.get("propagated_total", 0) / total if total else None
            fractions = [f for f in (trace_prop, log_prop) if f is not None]
            if fractions and max(fractions) >= 0.8 and traces["origins"].get(s, 0) <= 0.1 * max(traces["traced_requests"], 1):
                points = self.w.get("secondary_only", -20)
                scores[s] += points
                reasons[s].append(f"errors are secondary (propagated from a dependency) ({points:g})")

        evidence.append({"type": "error_category", "detail": "per-service error categories", "categories": categories})

        if foreign:
            evidence.append({
                "type": "concurrent_incidents",
                "detail": "services owned by concurrent incidents are not candidates here: "
                          + ", ".join(f"{s} ({iid})" for s, iid in sorted(foreign.items())),
                "owned_elsewhere": dict(sorted(foreign.items())),
                "requests_explained": traces.get("explained_by_concurrent", {}),
            })

        for s, rep in replicas.items():
            if rep["replica_specific"]:
                evidence.append({"type": "replica_comparison", "service": s,
                                 "detail": f"failures concentrated on pod {rep['suspect_pod']} while peers are healthy",
                                 **rep})
            else:
                evidence.append({"type": "replica_comparison", "service": s,
                                 "detail": "failures spread across replicas (service-wide)", **rep})

        # ---------------- confidence ----------------
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        top_service, top = ranked[0] if ranked else (None, 0.0)
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        if top > 0:
            confidence = min(1.0, top / 80.0) * (1 - 0.5 * max(0.0, second) / top)
        else:
            confidence = 0.0
        confidence = round(confidence, 3)
        has_direct = traces["origins"].get(top_service, 0) > 0 or (
            top_service in onsets and top_service in failing)
        certain = confidence >= self.cfg.get("min_confidence", 0.5) and has_direct

        # Several services failing on their own at the same time (no failing
        # dependency explains them) point to a shared cause such as the host,
        # the network or the platform: do not blame any single service.
        independent = sorted(s for s in anomalous
                             if not [d for d in self.graph.downstream_of(s, propagating_only=True)
                                     if d in failing_dependency])
        shared_cause = len(independent) >= self.cfg.get("shared_cause_min_services", 3)
        if shared_cause:
            certain = False
            evidence.append({"type": "shared_cause", "services": independent,
                             "detail": f"{len(independent)} independent services degraded together: "
                                       "probable shared cause (host / network / platform)"})

        probable_source = top_service if certain else None

        # ---------------- category / action class ----------------
        category, action_class, target = "unknown", "investigate", {}
        if probable_source:
            dep = deployments.get(probable_source)
            rep = replicas.get(probable_source, {})
            res = resources.get(probable_source)
            cat = categories.get(probable_source, {})
            # A bad release fails the pods running it; failures confined to one pod
            # whose healthy peer runs the same version point to that replica instead.
            pod_versions = (dep or {}).get("pod_versions", {})
            suspect_version = pod_versions.get(rep.get("suspect_pod"))
            peer_same_version = bool(rep.get("replica_specific")) and suspect_version is not None and any(
                pod_versions.get(p) == suspect_version for p in rep.get("pods", {}) if p != rep["suspect_pod"])
            if dep and dep["release_suspect"] and not peer_same_version:
                category, action_class = "bad_release", "rollback"
                target = {"service": probable_source, "version": dep["version"]}
            elif rep.get("replica_specific"):
                category, action_class = "unhealthy_replica", "restart_pod"
                target = {"service": probable_source, "pod": rep["suspect_pod"]}
            elif res:
                category, action_class = "resource_pressure", "scale_up"
                target = {"service": probable_source}
            elif cat.get("own_errors", {}).get("db_connection_error"):
                category = "dependency_failure"
                target = {"service": probable_source, "dependency": "database"}
            elif cat.get("slow_requests") and not cat.get("server_errors"):
                category = "latency_degradation"
                target = {"service": probable_source}
            else:
                category = "service_failure"
                target = {"service": probable_source}

        # ---------------- facts vs hypotheses ----------------
        facts = []
        for s, o in sorted(onsets.items(), key=lambda kv: kv[1]["time"]):
            facts.append(f"{s}: first symptom at {fmt(o['time'])} (from {o['source']})")
        for s, cat in categories.items():
            if cat["server_errors"] or cat["own_total"] or cat["propagated_total"] or cat["slow_requests"]:
                facts.append(f"{s}: {cat['server_errors']} HTTP 5xx, own errors {cat['own_errors'] or '{}'}, "
                             f"propagated {cat['propagated_errors'] or '{}'}, slow requests {cat['slow_requests']}")
        for s, dep in deployments.items():
            facts.append(f"{s}: version {dep['version']} started at {dep['started_at']}"
                         + (f" (previous {', '.join(dep['previous_versions'])})" if dep['previous_versions'] else ""))
        for s, rep in replicas.items():
            facts.append(f"{s}: per-pod 5xx rates " + ", ".join(
                f"{p}={v['server_error_rate']}" for p, v in rep["pods"].items()))
        if traces["traced_requests"]:
            facts.append(f"{traces['traced_requests']} failed requests traced; origin counts {traces['origins']}")
        if traces.get("explained_by_concurrent"):
            facts.append(f"failed requests set aside as explained by concurrent incidents: {traces['explained_by_concurrent']}")

        hypotheses = [{
            "service": s,
            "score": round(sc, 1),
            "reasons": reasons.get(s, []),
        } for s, sc in ranked]

        if probable_source:
            summary = f"Probable source: {probable_source} ({category}, confidence {confidence:.2f})"
        elif shared_cause:
            summary = (f"Uncertain: {len(independent)} independent services ({', '.join(independent)}) "
                       "degraded together - probable shared cause (host/network/platform); needs human investigation")
        else:
            summary = (f"Uncertain: no defensible single source (best candidate {top_service} at confidence "
                       f"{confidence:.2f}); needs human investigation")

        return {
            "analyzed_at": fmt(now),
            "candidates": candidates,
            "probable_source": probable_source,
            "best_candidate": top_service,
            "confidence": confidence,
            "uncertain": probable_source is None,
            "category": category,
            "suggested_action_class": action_class,
            "action_target": target,
            "summary": summary,
            "evidence": evidence,
            "confirmed_facts": facts,
            "hypotheses": hypotheses,
            "onset": fmt(onset_global),
            "slow_request_threshold_ms": {k: round(v, 1) for k, v in slow_ms.items()},
            "shared_cause_suspected": shared_cause,
        }

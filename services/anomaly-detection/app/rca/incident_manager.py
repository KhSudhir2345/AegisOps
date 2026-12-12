"""
Incident grouping and lifecycle (Phase 4.2 / 4.5).

  * an incident is opened on the first anomaly;
  * later anomalies are attached when they fall within group_window_seconds
    of the incident's last event AND their service is connected to an
    affected service in the dependency graph;
  * state machine: open -> investigating -> mitigating -> resolved | escalated
    (resolved after N quiet windows when nobody is mitigating);
  * every incident is re-analysed by the RCA analyzer while it is active.
"""

import logging
import threading
from datetime import datetime, timedelta, timezone

from app.rca.analyzer import fmt, parse_ts

log = logging.getLogger(__name__)

ACTIVE = ("open", "investigating", "mitigating")
# Incidents that still absorb related anomalies. An escalated incident is an
# ongoing problem owned by on-call: its continuing symptoms belong to it, and
# must not open a fresh incident that automation would act on again.
ONGOING = ACTIVE + ("escalated",)
TRANSITIONS = {
    "open": {"investigating", "mitigating", "resolved", "escalated"},
    "investigating": {"mitigating", "resolved", "escalated"},
    "mitigating": {"investigating", "resolved", "escalated"},
    "escalated": {"mitigating", "resolved"},
    "resolved": set(),
}
SEVERITY_ORDER = ["low", "medium", "high", "critical"]


class IncidentManager:

    def __init__(self, store, analyzer, graph, rca_config, window_seconds):
        self.store = store
        self.analyzer = analyzer
        self.graph = graph
        self.cfg = rca_config
        self.window_seconds = window_seconds
        self.lock = threading.RLock()
        self.clock = lambda: datetime.now(timezone.utc)   # replaceable for offline replay

    # ------------------------------------------------------------------

    def _find_incident(self, event):
        window_start = parse_ts(event["window_start"])
        group_window = timedelta(seconds=self.cfg.get("group_window_seconds", 120))
        named_targets = {t for t, n in ((event.get("supporting_data") or {})
                                        .get("downstream_errors_by_target") or {}).items() if n}
        best = None
        for incident in self.store.list(ONGOING):
            if incident.get("platform") and event.get("platform") and incident["platform"] != event["platform"]:
                continue
            last = parse_ts(incident["last_event_at"])
            if window_start - last > group_window:
                continue
            if self._related(event["service"], incident["affected_services"]):
                # Continuity first: a service already in an incident stays there
                # (otherwise an upstream service would hop to the newest incident).
                # Several concurrent incidents fit: prefer the one containing the
                # dependency this anomaly's own errors name, then the one sharing
                # most of its direct dependencies, then the most recent.
                affected = set(incident["affected_services"])
                key = (event["service"] in affected,
                       bool(named_targets & affected),
                       len(set(self.graph.downstream_of(event["service"])) & affected),
                       incident["last_event_at"])
                if best is None or key > best[0]:
                    best = (key, incident)
        return best[1] if best else None

    def _related(self, service, affected):
        """
        Does a new anomaly in `service` belong to an incident affecting `affected`?
          * same service, or `service` is upstream of an affected service
            (it is probably suffering from it);
          * `service` is downstream of an affected service A only when A's own
            failure is not already explained by an affected dependency of A
            (otherwise the gateway would pull every service into one incident).
        """
        affected = set(affected)
        for a in affected:
            if service == a or a in self.graph.all_downstream(service):
                return True
            if service in self.graph.all_downstream(a):
                if not (self.graph.all_downstream(a) & (affected - {a})):
                    return True
        return False

    def _new_incident(self, event):
        now = self.clock()
        incident = {
            "incident_id": self.store.next_id(),
            "status": "open",
            "platform": event.get("platform"),
            "created_at": fmt(now),
            "first_window_start": event["window_start"],
            "last_event_at": event["window_end"],
            "affected_services": [event["service"]],
            "severity": event["severity"],
            "anomaly_count": 0,
            "anomalies": [],
            "timeline": [],
            "probable_source": None,
            "confidence": 0.0,
            "category": "unknown",
            "suggested_action_class": "investigate",
            "rca_ready": False,
            "remediation": [],
        }
        self._timeline(incident, "incident_opened", f"opened on anomaly in {event['service']}",
                       time=event["window_end"], service=event["service"])
        return incident

    def _timeline(self, incident, kind, detail, time=None, service=None, **extra):
        entry = {"time": time or fmt(self.clock()), "event": kind, "detail": detail}
        if service:
            entry["service"] = service
        entry.update(extra)
        incident["timeline"].append(entry)

    def _attach(self, incident, event):
        compact = {k: event[k] for k in (
            "anomaly_id", "service", "window_start", "window_end", "severity", "score",
            "detectors", "contributing_features", "baseline", "observed", "consecutive_windows",
            "supporting_data")}
        incident["anomalies"].append(compact)
        incident["anomaly_count"] = len(incident["anomalies"])
        if event["service"] not in incident["affected_services"]:
            incident["affected_services"].append(event["service"])
        incident["last_event_at"] = max(incident["last_event_at"], event["window_end"])
        if SEVERITY_ORDER.index(event["severity"]) > SEVERITY_ORDER.index(incident["severity"]):
            incident["severity"] = event["severity"]
        if len(incident["affected_services"]) >= 2 and SEVERITY_ORDER.index(incident["severity"]) < 2:
            incident["severity"] = "high"
        top = ", ".join(f"{k}={v}" for k, v in list(event["contributing_features"].items())[:3])
        self._timeline(incident, "anomaly", f"{event['service']} {event['severity']} anomaly ({top})",
                       time=event["window_end"], service=event["service"], anomaly_id=event["anomaly_id"])

    # ------------------------------------------------------------------

    def process(self, events, now=None):
        """Attach anomaly events, re-run RCA, resolve quiet incidents."""
        now = now or self.clock()
        touched = {}
        min_shared = self.cfg.get("shared_cause_min_services", 3)
        with self.lock:
            # Deepest services first, so a failing dependency opens the incident
            # and the services calling it attach to it.
            ordered = sorted(events, key=lambda e: (e["window_start"], -self.graph.depth(e["service"])))
            unattached = []
            for event in ordered:
                found = self._find_incident(event)
                if found:
                    incident = touched.get(found["incident_id"], found)
                    self._attach(incident, event)
                    touched[incident["incident_id"]] = incident
                    self.store.save(incident)
                else:
                    unattached.append(event)

            # Several independent services degrading in the same window: one
            # incident flagged as a probable shared (infrastructure) cause.
            by_window = {}
            for event in unattached:
                by_window.setdefault(event["window_start"], []).append(event)
            for window_events in by_window.values():
                independent = {e["service"] for e in window_events
                               if not (set(self.graph.downstream_of(e["service"], propagating_only=True))
                                       & {x["service"] for x in window_events})}
                if len(independent) >= min_shared:
                    incident = self._new_incident(window_events[0])
                    incident["grouped_as_shared_cause"] = True
                    incident["shared_cause_suspected"] = True
                    for event in window_events:
                        self._attach(incident, event)
                    touched[incident["incident_id"]] = incident
                    self.store.save(incident)
                    continue
                for event in window_events:
                    found = self._find_incident(event)
                    incident = touched.get(found["incident_id"], found) if found else self._new_incident(event)
                    self._attach(incident, event)
                    touched[incident["incident_id"]] = incident
                    self.store.save(incident)

            # Re-analyse incidents still under investigation (analysis is frozen
            # once remediation starts, so the decision basis stays auditable).
            for incident in self.store.list(("open", "investigating")):
                iid = incident["incident_id"]
                incident = touched.get(iid, incident)
                last = parse_ts(incident["last_event_at"])
                if iid in touched or (now - last).total_seconds() <= 3 * self.window_seconds or not incident["rca_ready"]:
                    self._analyze(incident, now)
                    touched[iid] = incident

            # Resolve incidents that have been quiet.
            quiet = timedelta(seconds=self.cfg.get("quiet_windows_to_resolve", 8) * self.window_seconds)
            for incident in self.store.list(("open", "investigating")):
                incident = touched.get(incident["incident_id"], incident)
                if now - parse_ts(incident["last_event_at"]) > quiet:
                    self._set_status(incident, "resolved", "aiops-engine",
                                     f"no anomalies for {self.cfg.get('quiet_windows_to_resolve', 8)} windows; "
                                     "signals returned to baseline")
                    incident["resolution"] = "auto_quiet"
                    touched[incident["incident_id"]] = incident

            for incident in touched.values():
                self.store.save(incident)
        return list(touched)

    def _concurrent(self, incident):
        """Other active incidents whose time span overlaps this one."""
        margin = timedelta(seconds=self.cfg.get("group_window_seconds", 120))
        lo = parse_ts(incident["first_window_start"]) - margin
        hi = parse_ts(incident["last_event_at"]) + margin
        return [{"incident_id": other["incident_id"], "affected_services": list(other["affected_services"])}
                for other in self.store.list(ONGOING)
                if other["incident_id"] != incident["incident_id"]
                and other.get("platform") == incident.get("platform")
                and parse_ts(other["first_window_start"]) <= hi and parse_ts(other["last_event_at"]) >= lo]

    def _analyze(self, incident, now):
        try:
            result = self.analyzer.analyze(incident, now=now, concurrent=self._concurrent(incident))
        except Exception as error:  # never let RCA crash the loop
            log.exception("RCA failed for %s: %s", incident["incident_id"], error)
            return
        previous = (incident.get("probable_source"), incident.get("category"))
        incident["rca"] = result
        for key in ("probable_source", "confidence", "category", "suggested_action_class",
                    "action_target", "confirmed_facts", "hypotheses", "evidence", "summary",
                    "uncertain", "onset", "candidates", "best_candidate"):
            incident[key] = result[key]
        incident["shared_cause_suspected"] = bool(result.get("shared_cause_suspected")
                                                  or incident.get("grouped_as_shared_cause"))
        age = (now - parse_ts(incident["created_at"])).total_seconds()
        incident["rca_ready"] = age >= self.cfg.get("settle_seconds", 30)
        if incident["status"] == "open":
            self._set_status(incident, "investigating", "aiops-engine", "root cause analysis started")
        if (result["probable_source"], result["category"]) != previous:
            self._timeline(incident, "rca_update", result["summary"])

    # ------------------------------------------------------------------
    # API helpers
    # ------------------------------------------------------------------

    def _set_status(self, incident, status, actor, note):
        current = incident["status"]
        if status == current:
            return True
        if status not in TRANSITIONS.get(current, set()):
            return False
        incident["status"] = status
        if status == "resolved":
            incident["resolved_at"] = fmt(self.clock())
            onset = parse_ts(incident.get("onset") or incident["first_window_start"])
            incident["mttr_seconds"] = round((parse_ts(incident["resolved_at"]) - onset).total_seconds(), 1)
        if status == "escalated":
            incident["escalated_at"] = fmt(self.clock())
        self._timeline(incident, f"status_{status}", note or status, actor=actor)
        return True

    def update_status(self, incident_id, status, actor="unknown", note="", remediation=None, resolution=None):
        with self.lock:
            incident = self.store.get(incident_id)
            if incident is None:
                return None, "not_found"
            if remediation:
                incident.setdefault("remediation", []).append(remediation)
                self._timeline(incident, "remediation", remediation.get("summary", str(remediation)), actor=actor)
            if status and not self._set_status(incident, status, actor, note):
                self.store.save(incident)
                return incident, f"invalid transition {incident['status']} -> {status}"
            if resolution:
                incident["resolution"] = resolution
            self.store.save(incident)
            return incident, None

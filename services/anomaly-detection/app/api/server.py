"""
REST API of the AIOps engine (stdlib only).

  GET  /health                     liveness
  GET  /status                     engine loop status
  GET  /anomalies?service=&limit=  recent anomaly events
  GET  /incidents?status=a,b       incident list (newest first, without raw anomalies)
  GET  /incidents/{id}             full incident record
  POST /incidents/{id}/status      {"status", "actor", "note", "remediation", "resolution"}
  GET  /features/latest            latest feature window per service
  GET  /dependencies               dependency map
  GET  /                           incident dashboard (HTML)
"""

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

log = logging.getLogger(__name__)

DASHBOARD = Path(__file__).with_name("dashboard.html")


def summarize(incident):
    keep = ("incident_id", "status", "platform", "created_at", "updated_at", "first_window_start",
            "last_event_at", "affected_services", "probable_source", "best_candidate", "confidence",
            "severity", "category", "suggested_action_class", "action_target", "rca_ready",
            "anomaly_count", "summary", "uncertain", "onset", "resolved_at", "escalated_at",
            "mttr_seconds", "resolution")
    out = {k: incident.get(k) for k in keep}
    out["remediation_attempts"] = len(incident.get("remediation", []))
    return out


class ApiServer:

    def __init__(self, engine, host="0.0.0.0", port=8000):
        self.engine = engine
        self.host = host
        self.port = port
        self.httpd = None

    def start(self):
        engine = self.engine

        class Handler(BaseHTTPRequestHandler):

            def log_message(self, fmt, *args):
                log.debug("api: " + fmt, *args)

            def _send(self, code, payload, content_type="application/json"):
                body = payload if isinstance(payload, bytes) else json.dumps(payload, default=str, indent=2).encode()
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                url = urlparse(self.path)
                query = parse_qs(url.query)
                parts = [p for p in url.path.split("/") if p]
                try:
                    if url.path in ("/", "/ui"):
                        return self._send(200, DASHBOARD.read_bytes(), "text/html; charset=utf-8")
                    if url.path == "/health":
                        return self._send(200, {"status": "healthy", "service": "aiops-engine"})
                    if url.path == "/status":
                        return self._send(200, engine.status())
                    if url.path == "/dependencies":
                        return self._send(200, engine.graph.as_dict())
                    if url.path == "/features/latest":
                        return self._send(200, engine.latest_records)
                    if url.path == "/anomalies":
                        limit = int(query.get("limit", ["100"])[0])
                        service = query.get("service", [None])[0]
                        items = engine.anomaly_store.tail(limit=2000)
                        if service:
                            items = [a for a in items if a["service"] == service]
                        return self._send(200, list(reversed(items))[:limit])
                    if parts[:1] == ["incidents"] and len(parts) == 1:
                        statuses = query.get("status", [None])[0]
                        statuses = statuses.split(",") if statuses else None
                        items = engine.incidents.list(statuses)
                        if query.get("full", ["false"])[0] != "true":
                            items = [summarize(i) for i in items]
                        return self._send(200, items)
                    if parts[:1] == ["incidents"] and len(parts) == 2:
                        incident = engine.incidents.get(parts[1])
                        return self._send(200, incident) if incident else self._send(404, {"error": "not found"})
                    return self._send(404, {"error": "not found"})
                except Exception as error:
                    log.exception("API error")
                    return self._send(500, {"error": str(error)})

            def do_POST(self):
                parts = [p for p in urlparse(self.path).path.split("/") if p]
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    return self._send(400, {"error": "invalid JSON"})
                if len(parts) == 3 and parts[0] == "incidents" and parts[2] == "status":
                    incident, error = engine.incident_manager.update_status(
                        parts[1], body.get("status"), actor=body.get("actor", "api"),
                        note=body.get("note", ""), remediation=body.get("remediation"),
                        resolution=body.get("resolution"))
                    if incident is None:
                        return self._send(404, {"error": error})
                    if error:
                        return self._send(409, {"error": error, "incident": summarize(incident)})
                    return self._send(200, summarize(incident))
                return self._send(404, {"error": "not found"})

        self.httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="api")
        thread.start()
        log.info("API listening on %s:%s", self.host, self.port)
        return thread

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()

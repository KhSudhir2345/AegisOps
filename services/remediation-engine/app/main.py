"""
AegisOps remediation engine (Phase 5). The ONLY component that calls Kubernetes.

API (port 8001)
  GET  /health
  GET  /control                  {"auto_remediation": bool, "dry_run": bool}
  POST /control                  change kill switch / dry-run
  GET  /approvals                pending and decided approvals
  POST /approvals/{id}/approve   {"actor": "name"}
  POST /approvals/{id}/reject    {"actor": "name"}
  GET  /audit?limit=N            audit log
  GET  /state                    per-incident remediation state, cooldowns
"""

import json
import logging
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from app.actions import KubeActions
from app.audit import AuditLog
from app.config import settings
from app.engine import IncidentApi, Notifier, RemediationEngine
from app.policy import Policy
from app.verifier import PrometheusHealth, Verifier

log = logging.getLogger("remediation")


def build_engine():
    opts = settings.options
    policy = Policy(settings.rules, opts)
    actions = KubeActions(settings.NAMESPACE, opts.get("allowed_deployments", []), opts.get("scaling"))
    verifier = Verifier(actions, PrometheusHealth(settings.PROMETHEUS_URL), opts.get("verification", {}))
    audit = AuditLog(settings.DATA_DIR / "audit.jsonl", settings.ELASTICSEARCH_URL, settings.AUDIT_INDEX)
    notifier = Notifier(settings.NOTIFICATION_URL, settings.OPS_USER_ID, settings.ESCALATION_WEBHOOK_URL)
    return RemediationEngine(settings, policy, actions, verifier, audit, IncidentApi(settings.AIOPS_ENGINE_URL),
                             notifier)


def serve(engine):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            log.debug("api: " + fmt, *args)

        def _send(self, code, payload):
            body = json.dumps(payload, default=str, indent=2).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            try:
                return json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return {}

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/health":
                return self._send(200, {"status": "healthy", "service": "remediation-engine",
                                        "namespace": settings.NAMESPACE, **engine.control})
            if url.path == "/control":
                return self._send(200, engine.control)
            if url.path == "/approvals":
                return self._send(200, list(engine.state["approvals"].values()))
            if url.path == "/audit":
                limit = int(parse_qs(url.query).get("limit", ["200"])[0])
                return self._send(200, list(reversed(engine.audit.tail(limit))))
            if url.path == "/state":
                return self._send(200, {"incidents": engine.state["incidents"], "cooldowns": engine.state["cooldowns"]})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            body = self._body()
            if parts == ["control"]:
                return self._send(200, engine.set_control(body.get("auto_remediation"), body.get("dry_run"),
                                                          actor=body.get("actor", "api")))
            if len(parts) == 3 and parts[0] == "approvals" and parts[2] in ("approve", "reject"):
                approval, error = engine.decide_approval(parts[1], parts[2] == "approve", body.get("actor", "human"))
                return self._send(404 if error else 200, {"error": error} if error else approval)
            return self._send(404, {"error": "not found"})

    httpd = ThreadingHTTPServer(("0.0.0.0", settings.API_PORT), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    engine = build_engine()
    httpd = serve(engine)
    log.info("remediation engine started: namespace=%s auto=%s dry_run=%s",
             settings.NAMESPACE, engine.control["auto_remediation"], engine.control["dry_run"])
    signal.signal(signal.SIGTERM, lambda *_: engine.stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: engine.stop_event.set())
    engine.run_forever()
    httpd.shutdown()


if __name__ == "__main__":
    main()

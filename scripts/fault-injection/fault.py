#!/usr/bin/env python3
"""
Development-only fault injection CLI (uses the services' /admin/faults API).

  fault.py show
  fault.py set payment-service error_rate=0.6
  fault.py set payment-service latency_ms=6000
  fault.py set product-service db_failure=true
  fault.py set payment-service cpu_burn_ms=200
  fault.py set payment-service unready=true
  fault.py clear payment-service            (or: clear all)

Kubernetes (namespace aegisops): add --k8s; every pod of the service is
changed, or one pod with --pod <name>. Requires kubectl.
"""

import argparse
import json
import subprocess
import sys
import urllib.request

PORTS = {"api-gateway": 3000, "user-service": 3001, "product-service": 3002,
         "payment-service": 3003, "notification-service": 3004, "order-service": 3005}


def parse_assignments(items):
    body = {}
    for item in items:
        key, _, value = item.partition("=")
        if value.lower() in ("true", "false"):
            body[key] = value.lower() == "true"
        else:
            body[key] = float(value)
    return body


def compose_call(service, method, body=None, host="localhost"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://{host}:{PORTS[service]}/admin/faults", data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def k8s_pods(service, namespace):
    out = subprocess.run(["kubectl", "-n", namespace, "get", "pods", "-l", f"app={service}",
                          "--field-selector=status.phase=Running", "-o", "jsonpath={.items[*].metadata.name}"],
                         capture_output=True, text=True, check=True).stdout
    return out.split()


def k8s_call(pod, service, method, body, namespace):
    script = (f"fetch('http://localhost:{PORTS[service]}/admin/faults',{{method:'{method}',"
              f"headers:{{'Content-Type':'application/json'}},body:{json.dumps(json.dumps(body)) if body is not None else 'undefined'}}})"
              ".then(r=>r.text()).then(t=>console.log(t)).catch(e=>{console.error(e.message);process.exit(1)})")
    out = subprocess.run(["kubectl", "-n", namespace, "exec", pod, "-c", service, "--", "node", "-e", script],
                         capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(out.stderr.strip())
    return json.loads(out.stdout)


def apply(service, method, body, args):
    if args.k8s:
        pods = [args.pod] if args.pod else k8s_pods(service, args.namespace)
        return {pod: k8s_call(pod, service, method, body, args.namespace)["faults"] for pod in pods}
    return compose_call(service, method, body, args.host)["faults"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["show", "set", "clear"])
    parser.add_argument("service", nargs="?", default="all")
    parser.add_argument("assignments", nargs="*")
    parser.add_argument("--k8s", action="store_true")
    parser.add_argument("--pod")
    parser.add_argument("--namespace", default="aegisops")
    parser.add_argument("--host", default="localhost")
    args = parser.parse_args()

    services = list(PORTS) if args.service == "all" else [args.service]
    for service in services:
        if service not in PORTS:
            sys.exit(f"unknown service {service}")
        if args.command == "show":
            result = apply(service, "GET", None, args)
        elif args.command == "set":
            result = apply(service, "PUT", parse_assignments(args.assignments), args)
        else:
            result = apply(service, "DELETE", None, args)
        print(f"{service}: {json.dumps(result)}")


if __name__ == "__main__":
    main()

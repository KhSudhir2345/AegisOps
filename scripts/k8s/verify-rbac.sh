#!/usr/bin/env bash
# Phase 5.3: prove the remediation ServiceAccount has ONLY the permissions
# it needs (allowed checks must say yes, denied checks must say no).
set -uo pipefail
SA="system:serviceaccount:aiops-system:remediation-engine"
fail=0
check() {  # expected verb resource namespace
  local expected=$1; shift
  local got
  got=$(kubectl auth can-i "$@" --as="$SA" 2>/dev/null)
  if [[ "$got" == "$expected" ]]; then status=PASS; else status=FAIL; fail=1; fi
  printf '%-5s expected=%-3s got=%-3s  kubectl auth can-i %s\n' "$status" "$expected" "$got" "$*"
}
echo "== must be ALLOWED =="
check yes get deployments -n aegisops
check yes list deployments -n aegisops
check yes patch deployments -n aegisops
check yes patch deployments/scale -n aegisops
check yes list replicasets -n aegisops
check yes list pods -n aegisops
check yes delete pods -n aegisops
echo "== must be DENIED =="
check no get secrets -n aegisops
check no list secrets -n aiops-system
check no delete deployments -n aegisops
check no create deployments -n aegisops
check no create pods -n aegisops
check no create pods/exec -n aegisops
check no patch configmaps -n aegisops
check no patch deployments -n aiops-system
check no delete pods -n kube-system
check no list nodes
check no delete namespaces
check no create clusterrolebindings
echo "== AIOps engine (detector/RCA) has no API credentials =="
pod=$(kubectl -n aiops-system get pod -l app=aiops-engine -o jsonpath='{.items[0].metadata.name}')
if kubectl -n aiops-system exec "$pod" -- test -e /var/run/secrets/kubernetes.io/serviceaccount/token; then
  echo "FAIL  aiops-engine has a service account token mounted"; fail=1
else
  echo "PASS  aiops-engine has no service account token (cannot call Kubernetes)"
fi
exit $fail

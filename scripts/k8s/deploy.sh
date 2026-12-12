#!/usr/bin/env bash
# Deploy the application (namespace aegisops) and the AIOps stack
# (namespace aiops-system) to the current kubectl context (minikube).
#   PROFILE=lite scripts/k8s/deploy.sh   -> Filebeat ships straight to Elasticsearch (no Logstash)
set -euo pipefail
K8S="$(cd "$(dirname "$0")/../../infrastructure/k8s" && pwd)"
kubectl apply -f "$K8S/00-namespaces.yaml"
kubectl apply -f "$K8S/app/"
kubectl -n aegisops rollout status statefulset/postgres --timeout=180s
for d in user-service product-service payment-service notification-service order-service api-gateway; do
  kubectl -n aegisops rollout status deployment/$d --timeout=180s
done
kubectl apply -f "$K8S/aiops/"
if [ "${PROFILE:-full}" = "lite" ]; then
  # LITE: Filebeat -> host Elasticsearch directly (no Logstash on the host)
  kubectl apply -f "$K8S/lite/20-filebeat-config.yaml"
  kubectl -n aiops-system rollout restart daemonset/filebeat
fi
for d in prometheus aiops-engine remediation-engine; do
  kubectl -n aiops-system rollout status deployment/$d --timeout=180s
done
kubectl -n aiops-system rollout status daemonset/filebeat --timeout=180s
IP="$(minikube ip)"
echo
echo "API gateway:        http://$IP:30080"
echo "AIOps dashboard:    http://$IP:30800"
echo "Remediation engine: http://$IP:30801"
echo "Prometheus:         http://$IP:30090"

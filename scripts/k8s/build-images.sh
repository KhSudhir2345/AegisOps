#!/usr/bin/env bash
# Build all AegisOps images (incl. the deliberately faulty payment releases)
# and load them into minikube. Usage: scripts/k8s/build-images.sh [--no-load]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
"$ROOT/scripts/sync-shared.sh" >/dev/null

APPS=(api-gateway user-service product-service order-service payment-service notification-service)
IMAGES=()
for svc in "${APPS[@]}"; do
  docker build -q -t "aegisops/$svc:1.0.0" --build-arg APP_VERSION=1.0.0 "services/$svc"
  IMAGES+=("aegisops/$svc:1.0.0")
done

# Faulty releases: same code, built with a release defect (currency_bug).
for v in 2.0.0-faulty 2.1.0-faulty; do
  docker build -q -t "aegisops/payment-service:$v" --build-arg APP_VERSION=$v \
    --build-arg RELEASE_DEFECT=currency_bug services/payment-service
  IMAGES+=("aegisops/payment-service:$v")
done

docker build -q -t aegisops/aiops-engine:1.0.0 services/anomaly-detection
docker build -q -t aegisops/remediation-engine:1.0.0 services/remediation-engine
IMAGES+=(aegisops/aiops-engine:1.0.0 aegisops/remediation-engine:1.0.0)

if [[ "${1:-}" != "--no-load" ]]; then
  # Third-party images already present locally are loaded too (no registry pull needed).
  for img in postgres:17-alpine prom/prometheus:v2.55.1 docker.elastic.co/beats/filebeat:8.17.0 "${IMAGES[@]}"; do
    echo "loading $img into minikube"
    minikube image load "$img"
  done
fi

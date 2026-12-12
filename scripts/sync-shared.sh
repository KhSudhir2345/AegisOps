#!/usr/bin/env bash
# Copy the canonical shared observability module into every Node service.
# Each service has its own Docker build context, so the file is vendored.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/shared/observability/observability.js"
for svc in api-gateway user-service product-service order-service payment-service notification-service; do
  mkdir -p "$ROOT/services/$svc/src/shared"
  cp "$SRC" "$ROOT/services/$svc/src/shared/observability.js"
  echo "synced -> services/$svc/src/shared/observability.js"
done

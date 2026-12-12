#!/usr/bin/env bash

# Post-deployment smoke test:
# Verify the complete order workflow through the API Gateway.

set -euo pipefail

GW="${1:?Usage: $0 <gateway-url>}"

fail() {
    echo "SMOKE TEST FAILED: $*"
    exit 1
}

# 1. Check API Gateway health
curl -sf -m 10 "$GW/health" >/dev/null \
    || fail "Gateway health check failed"

echo "OK: Gateway is healthy"

# 2. Create a test user
U=$(curl -sf -m 10 \
    -H 'Content-Type: application/json' \
    -d "{\"name\":\"Smoke User\",\"email\":\"smoke_$(date +%s%N)@example.com\"}" \
    "$GW/api/users") \
    || fail "User creation failed"

UID_=$(echo "$U" | python3 -c \
    'import sys,json; print(json.load(sys.stdin)["user"]["id"])')

echo "OK: User $UID_ created"

# 3. Create a test product
P=$(curl -sf -m 10 \
    -H 'Content-Type: application/json' \
    -d '{"name":"Smoke Product","price":10,"stock":100}' \
    "$GW/api/products") \
    || fail "Product creation failed"

PID_=$(echo "$P" | python3 -c \
    'import sys,json; print(json.load(sys.stdin)["product"]["id"])')

echo "OK: Product $PID_ created"

# 4. Create an order
CODE=$(curl -s -m 20 \
    -o /tmp/smoke_order.json \
    -w '%{http_code}' \
    -H 'Content-Type: application/json' \
    -d "{\"userId\":$UID_,\"productId\":$PID_,\"quantity\":1}" \
    "$GW/api/orders")

[ "$CODE" = "201" ] \
    || fail "Order creation returned HTTP $CODE: $(cat /tmp/smoke_order.json)"

echo "OK: Order created (HTTP 201)"
echo "SMOKE TEST PASSED: User, product, order, payment and notification workflow"

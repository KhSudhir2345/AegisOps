# Phase 4 RCA evaluation

Runs overlapping a host (VM) freeze are excluded as invalid and listed separately.

| scenario | valid runs | passed | probable sources (per run) | median confidence | median fault->incident (s) | invalid (host stall) |
|---|---|---|---|---|---|---|
| payment_latency_timeouts | 2 | 2/2 | payment-service, payment-service | 0.88 | 19.3 | 0 |
| notification_only | 2 | 0/2 | uncertain, uncertain | 0.25 | 19.2 | 0 |
| unrelated_two_services | 2 | 2/2 | uncertain, user-service | 0.5 | 19.2 | 0 |
| conflicting_origins | 2 | 2/2 | uncertain, uncertain | 0.28 | 19.2 | 0 |
| payment_http_500 | 2 | 2/2 | payment-service, payment-service | 0.69 | 19.2 | 0 |
| product_db_failure | 2 | 2/2 | product-service, product-service | 0.69 | 19.1 | 0 |

Overall: 10/12 valid scenario runs passed (0 invalid because of host stalls).

# Phase 4 RCA evaluation

Runs overlapping a host (VM) freeze are excluded as invalid and listed separately.

| scenario | valid runs | passed | probable sources (per run) | median confidence | median fault->incident (s) | invalid (host stall) |
|---|---|---|---|---|---|---|
| payment_latency_timeouts | 5 | 5/5 | payment-service, payment-service, payment-service, payment-service, payment-service | 0.88 | 14.8 | 0 |
| notification_only | 5 | 5/5 | notification-service, notification-service, notification-service, notification-service, notification-service | 0.88 | 14.5 | 0 |
| unrelated_two_services | 5 | 5/5 | user-service+notification-service, user-service+notification-service, user-service+notification-service, user-service+notification-service, user-service+notification-service | 0.69 | 14.5 | 0 |
| conflicting_origins | 5 | 5/5 | uncertain, uncertain, uncertain, uncertain, uncertain | 0.28 | 14.5 | 0 |
| payment_http_500 | 5 | 5/5 | payment-service, payment-service, payment-service, payment-service, payment-service | 0.69 | 14.5 | 0 |
| product_db_failure | 5 | 5/5 | product-service, product-service, product-service, product-service, product-service | 0.69 | 14.4 | 0 |

Overall: 30/30 valid scenario runs passed (0 invalid because of host stalls).

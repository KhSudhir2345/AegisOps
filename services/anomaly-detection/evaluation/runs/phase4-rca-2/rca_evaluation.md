# Phase 4 RCA evaluation

Runs overlapping a host (VM) freeze are excluded as invalid and listed separately.

| scenario | valid runs | passed | probable sources (per run) | median confidence | median fault->incident (s) | invalid (host stall) |
|---|---|---|---|---|---|---|
| payment_latency_timeouts | 0 | 0/0 |  | - | - | 2 |
| notification_only | 0 | 0/0 |  | - | - | 2 |
| unrelated_two_services | 0 | 0/0 |  | - | - | 2 |
| conflicting_origins | 1 | 1/1 | uncertain | 0.23 | 13.9 | 1 |
| payment_http_500 | 0 | 0/0 |  | - | - | 1 |
| product_db_failure | 0 | 0/0 |  | - | - | 1 |

Overall: 1/1 valid scenario runs passed (9 invalid because of host stalls).

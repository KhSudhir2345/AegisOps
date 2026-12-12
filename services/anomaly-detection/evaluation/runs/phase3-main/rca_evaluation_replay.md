# Phase 4 RCA evaluation

| scenario | runs | passed | probable sources (per run) | median confidence | median fault->incident (s) |
|---|---|---|---|---|---|
| payment_http_500 | 5 | 2/5 | payment-service, uncertain, uncertain, payment-service, uncertain | 0.38 | 17.9 |
| payment_latency | 5 | 1/5 | uncertain, uncertain, payment-service, uncertain, uncertain | 0.32 | 13.5 |
| product_db_failure | 4 | 0/4 | user-service, uncertain, uncertain, uncertain | 0.44 | 94.8 |

Overall: 3/14 scenario runs passed.

# Phase 4 RCA evaluation

| scenario | runs | passed | probable sources (per run) | median confidence | median fault->incident (s) |
|---|---|---|---|---|---|
| payment_http_500 | 5 | 2/5 | uncertain, payment-service, product-service, api-gateway, payment-service | 0.62 | 37.2 |
| payment_latency | 5 | 0/5 | uncertain, uncertain, uncertain, uncertain, uncertain | 0.32 | 30.1 |
| product_db_failure | 4 | 1/4 | product-service, uncertain, uncertain, uncertain | 0.38 | 95.2 |

Overall: 3/14 scenario runs passed.

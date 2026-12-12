# Phase 4 RCA evaluation

| scenario | runs | passed | probable sources (per run) | median confidence | median fault->incident (s) |
|---|---|---|---|---|---|
| payment_http_500 | 5 | 0/5 | uncertain, uncertain, product-service, api-gateway, uncertain | 0.4 | 37.2 |
| payment_latency | 5 | 0/5 | uncertain, uncertain, uncertain, api-gateway, uncertain | 0.34 | 30.1 |
| product_db_failure | 4 | 0/4 | uncertain, uncertain, api-gateway, uncertain | 0.33 | 95.2 |

Overall: 0/14 scenario runs passed.

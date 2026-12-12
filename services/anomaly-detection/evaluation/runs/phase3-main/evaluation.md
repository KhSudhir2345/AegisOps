# Phase 3 detection evaluation - run `phase3-main`

- labelled fault injections: 14 (3 scenarios); healthy time scored: 0.33 h
- window 15 s, ingestion delay 8 s; delay = fault start -> anomaly emitted

| detector | payment_http_500 recall | payment_http_500 median delay (s) | payment_latency recall | payment_latency median delay (s) | product_db_failure recall | product_db_failure median delay (s) | overall recall | precision | FP / hour |
|---|---|---|---|---|---|---|---|---|---|
| zscore | 5/5 | 12.1 | 3/5 | 16.2 | 4/4 | 16.4 | 0.857 | 0.936 | 51.59 |
| mad | 5/5 | 12.1 | 5/5 | 19.8 | 4/4 | 16.4 | 1.0 | 0.924 | 66.76 |
| ewma | 5/5 | 12.1 | 3/5 | 16.2 | 4/4 | 16.4 | 0.857 | 0.909 | 75.86 |
| roc | 5/5 | 12.1 | 3/5 | 16.2 | 4/4 | 16.4 | 0.857 | 0.906 | 30.35 |
| threshold | 5/5 | 17.9 | 5/5 | 19.8 | 4/4 | 16.4 | 1.0 | 0.973 | 15.17 |
| iforest | 2/5 | 90.0 | 4/5 | 31.6 | 2/4 | 180.1 | 0.571 | 0.884 | 63.73 |
| ensemble | 5/5 | 12.5 | 5/5 | 20.1 | 4/4 | 17.1 | 1.0 | 0.927 | 63.73 |

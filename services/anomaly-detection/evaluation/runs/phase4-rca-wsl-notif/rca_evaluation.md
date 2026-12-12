# Phase 4 RCA evaluation

Runs overlapping a host (VM) freeze are excluded as invalid and listed separately.

| scenario | valid runs | passed | probable sources (per run) | median confidence | median fault->incident (s) | invalid (host stall) |
|---|---|---|---|---|---|---|
| notification_only | 2 | 2/2 | notification-service, notification-service | 0.88 | 15.0 | 0 |

Overall: 2/2 valid scenario runs passed (0 invalid because of host stalls).

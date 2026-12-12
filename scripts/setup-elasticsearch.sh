#!/usr/bin/env bash
# Install AegisOps index templates (application logs, anomalies, incidents,
# remediation audit). Safe to re-run.
set -euo pipefail
ES_URL="${ES_URL:-http://localhost:9200}"
DIR="$(cd "$(dirname "$0")/../infrastructure/logging/elasticsearch/templates" && pwd)"
for f in "$DIR"/*.json; do
  name="$(basename "$f" .json)"
  printf 'template %-12s ' "$name"
  curl -sf -XPUT "$ES_URL/_index_template/$name" -H 'Content-Type: application/json' --data-binary "@$f"
  echo
done

# Kibana data views for the AIOps records (anomalies, incidents, remediation audit).
KIBANA_URL="${KIBANA_URL:-http://localhost:5601}"
if curl -sf "$KIBANA_URL/api/status" >/dev/null; then
  for view in "aiops-logs-v2-*:@timestamp:AegisOps application logs" \
              "aiops-anomalies*:@timestamp:AegisOps anomalies" \
              "aiops-incidents*:@timestamp:AegisOps incidents" \
              "aiops-remediation-audit*:@timestamp:AegisOps remediation audit"; do
    IFS=: read -r pattern field name <<<"$view"
    id="aegisops-${pattern//[^a-z0-9]/-}"
    printf 'data view %-28s ' "$pattern"
    curl -s -XPOST "$KIBANA_URL/api/data_views/data_view" -H 'kbn-xsrf: true' -H 'Content-Type: application/json' \
      -d "{\"override\":true,\"data_view\":{\"id\":\"$id\",\"title\":\"$pattern\",\"name\":\"$name\",\"timeFieldName\":\"$field\"}}" \
      | grep -o '"title":"[^"]*"' || echo "(failed)"
  done
else
  echo "Kibana not reachable at $KIBANA_URL - skipping data views"
fi

import logging

import requests

from datetime import datetime, timedelta, timezone

from app.config import settings


log = logging.getLogger(__name__)

INFRA_PATHS = ("/metrics", "/health", "/ready", "/admin/faults", "/version")

LEVEL_MAPPING = {
    10: "trace",
    20: "debug",
    30: "info",
    40: "warn",
    50: "error",
    60: "fatal",
}

# Fields needed by the AIOps engine (keeps responses small).
SOURCE_FIELDS = [
    "@timestamp",
    "app.service", "app.version", "app.pod", "app.platform",
    "app.level", "app.msg", "app.event_type",
    "app.downstream_service", "app.downstream_status",
    "app.responseTime", "app.res.statusCode",
    "app.req.id", "app.req.method", "app.req.url",
    "app.err.message", "app.err.code", "app.err.type",
    "app.started_at", "app.time",
    "container.name", "container.labels.com_docker_compose_service",
    "kubernetes.pod.name", "kubernetes.labels.app",
]


def _iso(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return value


def is_infra_url(url):
    if not url:
        return False
    path = url.split("?")[0]
    return any(path == p or path.startswith(p + "/") for p in INFRA_PATHS)


class ElasticsearchCollector:

    def __init__(self, base_url=None, index=None, platform=None):

        self.base_url = (base_url or settings.ELASTICSEARCH_URL).rstrip("/")
        self.index = index or settings.LOG_INDEX
        self.platform = platform if platform is not None else settings.PLATFORM

        self.session = requests.Session()
        self.session.headers.update({
            "Content-Type": "application/json"
        })

    # -------------------------------------------------
    # 1. Check Elasticsearch connection
    # -------------------------------------------------

    def check_connection(self):

        try:
            response = self.session.get(self.base_url, timeout=5)
            response.raise_for_status()
            return True

        except requests.RequestException as error:
            log.warning("Elasticsearch connection failed: %s", error)
            return False

    # -------------------------------------------------
    # 2. Generic paginated search (search_after)
    # -------------------------------------------------

    def _base_filters(self):
        filters = [{"term": {"log_source": "application"}}]
        if self.platform:
            filters.append({"term": {"app.platform": self.platform}})
        return filters

    def search_all(self, query, max_docs=20000, page_size=2000):
        """Run a query and return all normalized hits (sorted by time)."""

        body = {
            "size": page_size,
            "_source": SOURCE_FIELDS,
            "sort": [{"@timestamp": "asc"}, {"_doc": "asc"}],
            "query": query,
        }

        logs = []

        while True:
            response = self.session.post(
                f"{self.base_url}/{self.index}/_search",
                params={"ignore_unavailable": "true", "allow_no_indices": "true"},
                json=body,
                timeout=30,
            )
            response.raise_for_status()
            hits = response.json().get("hits", {}).get("hits", [])

            for hit in hits:
                logs.append(self.normalize_log(hit["_source"]))

            if len(hits) < page_size or len(logs) >= max_docs:
                break

            body["search_after"] = hits[-1]["sort"]

        return logs

    def fetch_logs(self, start_time, end_time, batch_size=2000, extra_filters=None):
        """Fetch application logs in [start_time, end_time)."""

        filters = self._base_filters() + [{
            "range": {"@timestamp": {"gte": _iso(start_time), "lt": _iso(end_time)}}
        }]
        filters += extra_filters or []

        return self.search_all({"bool": {"filter": filters}}, page_size=batch_size)

    # -------------------------------------------------
    # 3. Fetch logs from the most recent time window
    # -------------------------------------------------

    def fetch_recent_logs(self, window_seconds=10):

        end_time = datetime.now(timezone.utc)
        start_time = end_time - timedelta(seconds=window_seconds)

        return self.fetch_logs(start_time, end_time)

    # -------------------------------------------------
    # 4. Queries used by root cause analysis
    # -------------------------------------------------

    def fetch_logs_by_request_ids(self, request_ids):
        if not request_ids:
            return []
        query = {"bool": {"filter": self._base_filters() + [
            {"terms": {"app.req.id": list(request_ids)}}
        ]}}
        return self.search_all(query)

    def fetch_events(self, event_types, start_time, end_time, services=None):
        filters = self._base_filters() + [
            {"terms": {"app.event_type": list(event_types)}},
            {"range": {"@timestamp": {"gte": _iso(start_time), "lte": _iso(end_time)}}},
        ]
        if services:
            filters.append({"terms": {"app.service": list(services)}})
        return self.search_all({"bool": {"filter": filters}})

    def version_track_record(self, service, start_time, end_time):
        """Business requests and HTTP 5xx per version of a service in a time range
        (health/metrics/admin endpoints excluded): {version: {requests, server_errors}}."""
        must_not = [{"term": {"app.req.url": p}} for p in INFRA_PATHS] + \
                   [{"prefix": {"app.req.url": p + "/"}} for p in INFRA_PATHS] + \
                   [{"prefix": {"app.req.url": p + "?"}} for p in INFRA_PATHS]
        body = {
            "size": 0,
            "query": {"bool": {
                "filter": self._base_filters() + [
                    {"term": {"app.service": service}},
                    {"terms": {"app.event_type": ["http_request", "http_client_error", "http_server_error"]}},
                    {"range": {"@timestamp": {"gte": _iso(start_time), "lt": _iso(end_time)}}},
                ],
                "must_not": must_not,
            }},
            "aggs": {"versions": {
                "terms": {"field": "app.version", "size": 50},
                "aggs": {"errors": {"filter": {"range": {"app.res.statusCode": {"gte": 500}}}}},
            }},
        }
        response = self.session.post(f"{self.base_url}/{self.index}/_search",
                                     params={"ignore_unavailable": "true", "allow_no_indices": "true"},
                                     json=body, timeout=30)
        response.raise_for_status()
        buckets = response.json().get("aggregations", {}).get("versions", {}).get("buckets", [])
        return {b["key"]: {"requests": b["doc_count"], "server_errors": b["errors"]["doc_count"]} for b in buckets}

    def fetch_problem_logs(self, start_time, end_time, slow_ms=2000):
        """Warn/error logs and slow requests in a time range."""
        filters = self._base_filters() + [
            {"range": {"@timestamp": {"gte": _iso(start_time), "lte": _iso(end_time)}}},
        ]
        should = [
            {"range": {"app.level": {"gte": 50}}},
            {"range": {"app.responseTime": {"gte": slow_ms}}},
        ]
        return self.search_all({"bool": {"filter": filters, "should": should, "minimum_should_match": 1}})

    # -------------------------------------------------
    # 5. Normalize individual log documents
    # -------------------------------------------------

    def normalize_log(self, document):

        app = document.get("app", {}) or {}
        container = document.get("container", {}) or {}
        labels = container.get("labels", {}) or {}
        kubernetes = document.get("kubernetes", {}) or {}

        request_data = app.get("req", {}) or {}
        response_data = app.get("res", {}) or {}
        error_data = app.get("err", {}) or {}

        raw_level = app.get("level")
        level = LEVEL_MAPPING.get(raw_level, "unknown")

        service = app.get("service") if isinstance(app.get("service"), str) else None

        if not service:
            service = labels.get("com_docker_compose_service")

        if not service:
            service = (kubernetes.get("labels") or {}).get("app")

        if not service:
            service = container.get("name") or "unknown"
            if service.startswith("aiops-"):
                service = service[6:]

        request_url = request_data.get("url")

        return {
            "timestamp": document.get("@timestamp"),
            "service": service,
            "container": container.get("name"),
            "pod": app.get("pod") or (kubernetes.get("pod") or {}).get("name") or container.get("name"),
            "version": app.get("version"),
            "level": level,
            "level_num": raw_level if isinstance(raw_level, int) else None,
            "message": app.get("msg"),
            "event_type": app.get("event_type"),
            "downstream_service": app.get("downstream_service"),
            "downstream_status": app.get("downstream_status"),
            "error_message": error_data.get("message"),
            "error_code": error_data.get("code"),
            "response_time": app.get("responseTime"),
            "status_code": response_data.get("statusCode"),
            "request_id": request_data.get("id"),
            "method": request_data.get("method"),
            "url": request_url,
            "started_at": app.get("started_at"),
            "is_metrics_scrape": request_url == "/metrics",
            "is_infra": is_infra_url(request_url),
        }

    # -------------------------------------------------
    # 6. Group logs by service
    # -------------------------------------------------

    def group_by_service(self, logs):

        grouped = {}

        for entry in logs:
            grouped.setdefault(entry["service"], []).append(entry)

        return grouped


class ElasticsearchWriter:
    """Writes anomaly events, incidents and audit records to Elasticsearch."""

    def __init__(self, base_url=None):
        self.base_url = (base_url or settings.ELASTICSEARCH_URL).rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({"Content-Type": "application/json"})

    def index(self, index, document, doc_id=None):
        url = f"{self.base_url}/{index}/_doc"
        if doc_id:
            url += f"/{doc_id}"
        try:
            response = self.session.put(url, json=document, timeout=10) if doc_id else \
                self.session.post(url, json=document, timeout=10)
            response.raise_for_status()
            return True
        except requests.RequestException as error:
            log.warning("Could not index document into %s: %s", index, error)
            return False

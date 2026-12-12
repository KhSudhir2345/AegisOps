import requests
from app.config import settings


class PrometheusCollector:

    def __init__(self):
        self.base_url = settings.PROMETHEUS_URL.rstrip("/")
        self.session = requests.Session()

    def check_connection(self):
        try:
            response = self.session.get(
                f"{self.base_url}/-/healthy",
                timeout=5
            )

            response.raise_for_status()
            return True

        except requests.RequestException as error:
            print(f"Prometheus connection failed: {error}")
            return False

    def get_metric_names(self):
        """
        Retrieve all metric names currently stored in Prometheus.
        """

        try:
            response = self.session.get(
                f"{self.base_url}/api/v1/label/__name__/values",
                timeout=15
            )

            response.raise_for_status()
            result = response.json()

            if result.get("status") != "success":
                raise RuntimeError(
                    f"Prometheus API error: {result}"
                )

            return result.get("data", [])

        except requests.RequestException as error:
            print(f"Failed to retrieve metric names: {error}")
            raise

    def query(self, promql, time=None):
        """
        Execute an instant PromQL query.

        If time is provided, evaluate the query at that timestamp.
        Otherwise, evaluate it at the current time.
        """

        try:
            params = {"query": promql}

            if time is not None:
                params["time"] = time

            response = self.session.get(
                f"{self.base_url}/api/v1/query",
                params=params,
                timeout=15
            )

            response.raise_for_status()
            result = response.json()

            if result.get("status") != "success":
                raise RuntimeError(
                    f"Prometheus query failed: {result}"
                )

            return result["data"]["result"]

        except requests.RequestException as error:
            print(f"Prometheus query failed: {error}")
            raise

    def query_range(self, promql, start, end, step="15s"):
        """
        Execute a range PromQL query over a time interval.

        start and end can be Unix timestamps or supported
        Prometheus timestamp strings.
        """

        try:
            response = self.session.get(
                f"{self.base_url}/api/v1/query_range",
                params={
                    "query": promql,
                    "start": start,
                    "end": end,
                    "step": step
                },
                timeout=30
            )

            response.raise_for_status()
            result = response.json()

            if result.get("status") != "success":
                raise RuntimeError(
                    f"Prometheus range query failed: {result}"
                )

            return result["data"]["result"]

        except requests.RequestException as error:
            print(f"Prometheus range query failed: {error}")
            raise

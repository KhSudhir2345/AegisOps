from datetime import datetime, timedelta, timezone

from app.collectors.elasticsearch_collector import (
    ElasticsearchCollector
)


collector = ElasticsearchCollector()


# Test 1: Connection

print("\nChecking Elasticsearch connection...")

if collector.check_connection():

    print("Elasticsearch connected successfully!")

else:

    print("Connection failed!")
    exit(1)


# Test 2: Fetch logs

print("\nFetching recent logs...")

end_time = datetime.now(timezone.utc)

start_time = end_time - timedelta(minutes=10)

logs = collector.fetch_logs(
    start_time.isoformat(),
    end_time.isoformat()
)

print(f"Total logs fetched: {len(logs)}")


# Test 3: Display sample

if logs:

    print("\nSample normalized log:")

    print(logs[0])


# Test 4: Group logs

grouped = collector.group_by_service(logs)

print("\nLogs grouped by service:")

for service, service_logs in grouped.items():

    print(f"{service}: {len(service_logs)} logs")

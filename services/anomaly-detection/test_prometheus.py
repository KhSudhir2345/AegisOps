from app.collectors.prometheus_collector import PrometheusCollector

collector = PrometheusCollector()

print("\nChecking Prometheus connection...")

if not collector.check_connection():
    print("Connection failed!")
    exit(1)

print("Prometheus connected successfully!")


print("\nRetrieving available metric names...")

metric_names = collector.get_metric_names()

print(f"Total metric names: {len(metric_names)}")

print("\nAvailable metrics:")

for name in metric_names:
    print(name)


print("\nTesting instant query...")

result = collector.query("up")

print("Prometheus target status:")

for item in result:
    print({
        "labels": item["metric"],
        "value": item["value"]
    })

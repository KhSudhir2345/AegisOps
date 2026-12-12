#!/usr/bin/env python3
"""
Steady, repeatable e-commerce traffic through the API Gateway.

  python3 scripts/traffic_generator.py --rps 5 --duration 600

Requests are issued at a fixed average rate by a worker pool, so a slow or
failing backend does not reduce the offered load (needed for fair detection
experiments). Stdlib only.
"""

import argparse
import json
import random
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

MIX = [  # (weight, action)
    (35, "create_order"),
    (20, "get_product"),
    (8, "list_products"),
    (17, "get_user"),
    (12, "get_order"),
    (4, "list_notifications"),
    (4, "invalid"),
]


class TrafficGenerator:

    def __init__(self, base_url="http://localhost:3000", rps=5.0, seed=None, workers=32, quiet=True):
        self.base = base_url.rstrip("/")
        self.rps = rps
        self.rng = random.Random(seed)
        self.pool = ThreadPoolExecutor(max_workers=workers)
        self.quiet = quiet
        self.stop_event = threading.Event()
        self.users, self.products, self.orders = [], [], []
        self.stats = {"sent": 0, "2xx": 0, "4xx": 0, "5xx": 0, "error": 0}
        self.lock = threading.Lock()

    def _call(self, method, path, body=None, timeout=15):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status, payload = resp.status, resp.read()
        except urllib.error.HTTPError as err:
            status, payload = err.code, err.read()
        except Exception:
            status, payload = None, b""
        with self.lock:
            self.stats["sent"] += 1
            key = "error" if status is None else f"{status // 100}xx"
            self.stats[key] = self.stats.get(key, 0) + 1
        try:
            return status, json.loads(payload or b"{}")
        except ValueError:
            return status, {}

    def seed_data(self, users=8, products=8):
        for _ in range(users):
            s, body = self._call("POST", "/api/users", {"name": "Load User", "email": f"load_{uuid.uuid4().hex}@example.com"})
            if s == 201:
                self.users.append(int(body["user"]["id"]))
        for _ in range(products):
            s, body = self._call("POST", "/api/products", {"name": f"Load Product {uuid.uuid4().hex[:6]}",
                                                            "price": round(self.rng.uniform(5, 500), 2), "stock": 1000000})
            if s == 201:
                self.products.append(int(body["product"]["id"]))
        if not self.users or not self.products:
            raise RuntimeError("could not create seed users/products - is the gateway up?")

    def _one(self):
        action = self.rng.choices([a for _, a in MIX], weights=[w for w, _ in MIX])[0]
        if action == "create_order":
            s, body = self._call("POST", "/api/orders", {"userId": self.rng.choice(self.users),
                                                         "productId": self.rng.choice(self.products), "quantity": 1})
            if s == 201 and body.get("order", {}).get("id"):
                self.orders.append(int(body["order"]["id"]))
                self.orders = self.orders[-500:]
        elif action == "get_product":
            self._call("GET", f"/api/products/{self.rng.choice(self.products)}")
        elif action == "list_products":
            self._call("GET", "/api/products")
        elif action == "get_user":
            self._call("GET", f"/api/users/{self.rng.choice(self.users)}")
        elif action == "get_order":
            if self.orders:
                self._call("GET", f"/api/orders/{self.rng.choice(self.orders)}")
        elif action == "list_notifications":
            self._call("GET", "/api/notifications")
        else:
            self._call("GET", "/api/unknown-route")

    def run(self, duration=None):
        start = time.time()
        next_at = start
        while not self.stop_event.is_set() and (duration is None or time.time() - start < duration):
            self.pool.submit(self._one)
            next_at += self.rng.expovariate(self.rps)
            delay = next_at - time.time()
            if delay > 0:
                self.stop_event.wait(delay)
        return self.stats

    def start_background(self):
        thread = threading.Thread(target=self.run, daemon=True, name="traffic")
        thread.start()
        return thread

    def stop(self):
        self.stop_event.set()
        self.pool.shutdown(wait=False, cancel_futures=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://localhost:3000")
    parser.add_argument("--rps", type=float, default=5.0)
    parser.add_argument("--duration", type=float, default=300)
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args()
    gen = TrafficGenerator(args.base_url, args.rps, args.seed)
    gen.seed_data()
    print(f"sending ~{args.rps} req/s for {args.duration}s to {args.base_url} ...")
    stats = gen.run(args.duration)
    gen.stop()
    print(json.dumps(stats))


if __name__ == "__main__":
    main()

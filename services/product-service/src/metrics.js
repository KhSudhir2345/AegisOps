const client = require("prom-client");

const register = new client.Registry();

function registerMetrics(app, serviceName) {
    register.setDefaultLabels({
        service: serviceName,
    });

    // Collect default Node.js process metrics.
    client.collectDefaultMetrics({
        register,
    });

    // Count all completed HTTP requests.
    const httpRequestsTotal = new client.Counter({
        name: "http_requests_total",
        help: "Total number of HTTP requests",
        labelNames: ["method", "route", "status_code"],
        registers: [register],
    });

    // Count HTTP error responses (4xx and 5xx).
    const httpRequestsErrorsTotal = new client.Counter({
        name: "http_requests_errors_total",
        help: "Total number of HTTP error responses",
        labelNames: ["method", "route", "status_code"],
        registers: [register],
    });

    // Measure HTTP request duration in seconds.
    const httpRequestDuration = new client.Histogram({
        name: "http_request_duration_seconds",
        help: "HTTP request duration in seconds",
        labelNames: ["method", "route", "status_code"],
        buckets: [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5],
        registers: [register],
    });

    // Expose the metrics endpoint.
    // Prometheus scrapes this endpoint periodically.
    app.get("/metrics", async (req, res) => {
        res.set("Content-Type", register.contentType);
        res.end(await register.metrics());
    });

    // Measure requests without interfering with Pino or correlation IDs.
    app.use((req, res, next) => {
        // Do not count Prometheus scrapes as normal application requests.
        if (req.path === "/metrics") {
            return next();
        }

        const startTime = process.hrtime.bigint();

        res.on("finish", () => {
            const duration =
                Number(process.hrtime.bigint() - startTime) / 1e9;

            // Prefer the Express route template over the raw URL.
            // This avoids creating a separate metric for every resource ID.
            const route = req.route
                ? `${req.baseUrl || ""}${req.route.path}`
                : "unmatched";

            const labels = {
                method: req.method,
                route,
                status_code: String(res.statusCode),
            };

            httpRequestsTotal.inc(labels);
            httpRequestDuration.observe(labels, duration);

            if (res.statusCode >= 400) {
                httpRequestsErrorsTotal.inc(labels);
            }
        });

        next();
    });
}

module.exports = { registerMetrics };

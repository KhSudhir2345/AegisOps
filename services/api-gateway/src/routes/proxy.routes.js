const express = require("express");
const { createProxyMiddleware } = require("http-proxy-middleware");

const UPSTREAM_TIMEOUT_MS = Number(process.env.UPSTREAM_TIMEOUT_MS || 10000);

const router = express.Router();

const services = {
    users: process.env.USER_SERVICE_URL || "http://user-service:3001",
    products: process.env.PRODUCT_SERVICE_URL || "http://product-service:3002",
    payments: process.env.PAYMENT_SERVICE_URL || "http://payment-service:3003",
    notifications: process.env.NOTIFICATION_SERVICE_URL || "http://notification-service:3004",
    orders: process.env.ORDER_SERVICE_URL || "http://order-service:3005",
};

// Forward requests to the appropriate microservice.
const proxy = createProxyMiddleware({
    target: services.users,

    router: (req) => {
        const path = req.originalUrl;

        if (path.startsWith("/api/users")) {
            return services.users;
        }

        if (path.startsWith("/api/products")) {
            return services.products;
        }

        if (path.startsWith("/api/payments")) {
            return services.payments;
        }

        if (path.startsWith("/api/notifications")) {
            return services.notifications;
        }

        if (path.startsWith("/api/orders")) {
            return services.orders;
        }

        return services.users;
    },

    pathRewrite: (path) => {
        return path.replace(/^\/api/, "");
    },

    changeOrigin: true,

    proxyTimeout: UPSTREAM_TIMEOUT_MS,

    on: {
        // Forward the Gateway's correlation ID to the target service.
        proxyReq: (proxyReq, req, res) => {
            proxyReq.setHeader("X-Request-ID", req.id);
        },

        error: (err, req, res) => {
            const target = (req.originalUrl.match(/^\/api\/([a-z]+)/) || [])[1];
            const log = req.log || console;
            log.error({
                event_type: /timeout|ETIMEDOUT|ECONNRESET|socket hang up/i.test(err.code || err.message)
                    ? "downstream_timeout" : "downstream_unreachable",
                downstream_service: target ? `${target.replace(/s$/, "")}-service` : "unknown",
                err: { message: err.message, code: err.code },
            }, "Upstream service request failed");

            if (!res.headersSent) {
                res.writeHead(502, {
                    "Content-Type": "application/json",
                });

                res.end(JSON.stringify({
                    error: "Upstream service unavailable",
                }));
            }
        },
    },
});

// Only proxy requests belonging to known API paths.
router.use((req, res, next) => {
    const validPrefixes = [
        "/api/users",
        "/api/products",
        "/api/payments",
        "/api/notifications",
        "/api/orders",
    ];

    const isValid = validPrefixes.some(
        prefix =>
            req.originalUrl === prefix ||
            req.originalUrl.startsWith(`${prefix}/`) ||
            req.originalUrl.startsWith(`${prefix}?`)
    );

    if (!isValid) {
        return res.status(404).json({
            error: "API route not found",
        });
    }

    proxy(req, res, next);
});

module.exports = router;

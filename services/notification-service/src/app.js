const express = require("express");
const { registerMetrics } = require("./metrics");
const { createObservability } = require("./shared/observability");
const pool = require("./config/db");

const notificationRoutes = require("./routes/notification.routes");

const app = express();

// Structured logging, request-ID propagation, health/readiness and
// development-only fault injection (see shared/observability).
const obs = createObservability({
    serviceName: "notification-service",
    pool,
    legacyEnvPrefix: null,
});
app.locals.obs = obs;

app.use(obs.requestId);
app.use(obs.httpLogger);

registerMetrics(app, "notification-service");

app.use(express.json());

obs.registerEndpoints(app);

app.use("/notifications", obs.faultMiddleware, notificationRoutes);

module.exports = app;

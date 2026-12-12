const express = require("express");
const { registerMetrics } = require("./metrics");
const { createObservability } = require("./shared/observability");
const pool = require("./config/db");

const orderRoutes = require("./routes/order.routes");

const app = express();

// Structured logging, request-ID propagation, health/readiness and
// development-only fault injection (see shared/observability).
const obs = createObservability({
    serviceName: "order-service",
    pool,
});
app.locals.obs = obs;

app.use(obs.requestId);
app.use(obs.httpLogger);

registerMetrics(app, "order-service");

app.use(express.json());

obs.registerEndpoints(app);

app.use("/orders", obs.faultMiddleware, orderRoutes);

module.exports = app;

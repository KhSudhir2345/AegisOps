const express = require("express");
const { registerMetrics } = require("./metrics");
const { createObservability } = require("./shared/observability");
const pool = require("./config/db");

const paymentRoutes = require("./routes/payment.routes");

const app = express();

// Structured logging, request-ID propagation, health/readiness and
// development-only fault injection (see shared/observability).
const obs = createObservability({
    serviceName: "payment-service",
    pool,
    legacyEnvPrefix: "PAYMENT",
});
app.locals.obs = obs;

app.use(obs.requestId);
app.use(obs.httpLogger);

registerMetrics(app, "payment-service");

app.use(express.json());

obs.registerEndpoints(app);

app.use("/payments", obs.faultMiddleware, paymentRoutes);

module.exports = app;

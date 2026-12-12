const express = require("express");
const { registerMetrics } = require("./metrics");
const { createObservability } = require("./shared/observability");
const pool = require("./config/db");

const productRoutes = require("./routes/product.routes");

const app = express();

// Structured logging, request-ID propagation, health/readiness and
// development-only fault injection (see shared/observability).
const obs = createObservability({
    serviceName: "product-service",
    pool,
    legacyEnvPrefix: null,
});
app.locals.obs = obs;

app.use(obs.requestId);
app.use(obs.httpLogger);

registerMetrics(app, "product-service");

app.use(express.json());

obs.registerEndpoints(app);

app.use("/products", obs.faultMiddleware, productRoutes);

module.exports = app;

const express = require("express");
const { registerMetrics } = require("./metrics");
const { createObservability } = require("./shared/observability");

const proxyRoutes = require("./routes/proxy.routes");

const app = express();

// The gateway always generates a fresh correlation ID for external
// requests (it is the trust boundary), then forwards it downstream.
const obs = createObservability({ serviceName: "api-gateway" });
app.locals.obs = obs;

app.use((req, res, next) => {
    delete req.headers["x-request-id"];
    next();
});
app.use(obs.requestId);
app.use(obs.httpLogger);

registerMetrics(app, "api-gateway");

// Health, readiness and (optional) fault admin endpoints need a JSON body
// parser, but proxied requests must keep their raw body stream.
app.use(["/admin"], express.json());
obs.registerEndpoints(app);

app.use(obs.faultMiddleware, proxyRoutes);

module.exports = app;

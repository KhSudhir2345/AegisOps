/*
 * AegisOps shared observability + fault-injection module.
 *
 * CANONICAL SOURCE: shared/observability/observability.js
 * Each service gets a copy in src/shared/observability.js via
 *   scripts/sync-shared.sh
 * (every service has its own Docker build context, so the file is copied
 * rather than imported across folders). Edit the canonical file, then sync.
 *
 * Provides:
 *   - structured JSON logger (pino) with service, version, pod, platform
 *   - request-ID propagation middleware (X-Request-ID)
 *   - HTTP access logging with severity by status (5xx=error, 4xx=warn)
 *   - error classification helper (event_type for RCA)
 *   - development-only fault injection (error rate, latency, CPU burn,
 *     database failure, readiness failure), controllable through
 *     environment variables (ConfigMap) and an optional admin API
 *   - /health (liveness) and /ready (readiness incl. DB check) handlers
 */

const os = require("node:os");
const { randomUUID } = require("node:crypto");
const pino = require("pino");
const pinoHttp = require("pino-http");

const UUID_RE =
    /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

// Paths that are infrastructure traffic, not business traffic.
const INFRA_PATHS = ["/metrics", "/health", "/ready", "/admin/faults"];

function isInfraPath(url = "") {
    const path = url.split("?")[0];
    return INFRA_PATHS.some(p => path === p || path.startsWith(`${p}/`));
}

function toNumber(value, fallback) {
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
}

function toBool(value) {
    return ["1", "true", "yes", "on"].includes(String(value || "").toLowerCase());
}

/*
 * Map an exception to a stable error category used by the RCA engine.
 */
function classifyError(error) {
    if (!error) return "internal_error";

    const code = error.code || (error.cause && error.cause.code) || "";
    const name = error.name || "";
    const message = String(error.message || "");

    if (name === "TimeoutError" || name === "AbortError" || /timeout|timed out/i.test(message)) {
        return "timeout";
    }

    const dbCodes = ["ECONNREFUSED", "ENOTFOUND", "EHOSTUNREACH", "ECONNRESET", "57P01", "57P03"];
    if (dbCodes.includes(code) || /^08/.test(code) || /database|postgres|connection terminated/i.test(message)) {
        return error.isDownstream ? "downstream_unreachable" : "db_connection_error";
    }

    if (error.isDownstream) return "downstream_error";

    return "internal_error";
}

function createObservability({ serviceName, pool = null, legacyEnvPrefix = null }) {
    const version = process.env.APP_VERSION || "1.0.0";
    const pod = process.env.POD_NAME || os.hostname();
    const platform = process.env.DEPLOY_ENV || "compose";
    const startedAt = new Date().toISOString();

    const logger = pino({
        level: process.env.LOG_LEVEL || "info",
        base: {
            service: serviceName,
            version,
            pod,
            node: process.env.NODE_NAME || undefined,
            namespace: process.env.POD_NAMESPACE || undefined,
            platform,
        },
    });

    // ------------------------------------------------------------------
    // Fault state (development only; everything disabled by default)
    // ------------------------------------------------------------------

    const legacy = (suffix) =>
        legacyEnvPrefix ? process.env[`${legacyEnvPrefix}_${suffix}`] : undefined;

    const initialFaults = () => ({
        error_rate: toNumber(process.env.FAULT_ERROR_RATE ?? legacy("FAILURE_RATE"), 0),
        latency_ms: toNumber(process.env.FAULT_LATENCY_MS ?? legacy("DELAY_MS"), 0),
        cpu_burn_ms: toNumber(process.env.FAULT_CPU_BURN_MS, 0),
        db_failure: toBool(process.env.FAULT_DB_FAILURE),
        unready: toBool(process.env.FAULT_UNREADY),
    });

    const faults = initialFaults();
    const adminEnabled = toBool(process.env.FAULT_ADMIN_ENABLED);

    function validateFaults(candidate) {
        const errors = [];
        if (!(candidate.error_rate >= 0 && candidate.error_rate <= 1)) errors.push("error_rate must be within [0, 1]");
        if (!(candidate.latency_ms >= 0 && candidate.latency_ms <= 60000)) errors.push("latency_ms must be within [0, 60000]");
        if (!(candidate.cpu_burn_ms >= 0 && candidate.cpu_burn_ms <= 5000)) errors.push("cpu_burn_ms must be within [0, 5000]");
        return errors;
    }

    const startupErrors = validateFaults(faults);
    if (startupErrors.length) {
        logger.error({ event_type: "fault_config_invalid", errors: startupErrors }, "Invalid fault-injection configuration; faults disabled");
        Object.assign(faults, { error_rate: 0, latency_ms: 0, cpu_burn_ms: 0, db_failure: false, unready: false });
    }

    const anyFaultActive = () =>
        faults.error_rate > 0 || faults.latency_ms > 0 || faults.cpu_burn_ms > 0 || faults.db_failure || faults.unready;

    // Simulated database outage: every query rejects like a refused connection.
    if (pool && typeof pool.query === "function") {
        const originalQuery = pool.query.bind(pool);
        pool.query = (...args) => {
            if (faults.db_failure) {
                const err = new Error("connect ECONNREFUSED postgres:5432 (simulated database outage)");
                err.code = "ECONNREFUSED";
                return Promise.reject(err);
            }
            return originalQuery(...args);
        };
    }

    // ------------------------------------------------------------------
    // Middleware
    // ------------------------------------------------------------------

    function requestId(req, res, next) {
        const incoming = req.headers["x-request-id"];
        req.id = typeof incoming === "string" && UUID_RE.test(incoming) ? incoming : randomUUID();
        res.setHeader("X-Request-ID", req.id);
        next();
    }

    const httpLogger = pinoHttp({
        logger,
        genReqId: (req) => req.id,
        customLogLevel: (req, res, err) => {
            if (err || res.statusCode >= 500) return "error";
            if (res.statusCode >= 400) return "warn";
            return "info";
        },
        // Tag only the access-log line (not every req.log call) with an
        // event type, so explicit event_type fields are never duplicated.
        customSuccessObject: (req, res, val) => ({
            ...val,
            event_type: res.statusCode >= 500 ? "http_server_error"
                : res.statusCode >= 400 ? "http_client_error" : "http_request",
        }),
        customErrorObject: (req, res, err, val) => ({ ...val, event_type: "http_server_error" }),
        autoLogging: { ignore: (req) => isInfraPath(req.url) },
    });

    async function faultMiddleware(req, res, next) {
        if (faults.latency_ms > 0) {
            await new Promise(resolve => setTimeout(resolve, faults.latency_ms));
        }

        if (faults.cpu_burn_ms > 0) {
            const until = Date.now() + faults.cpu_burn_ms;
            // Deliberate busy loop to create CPU pressure.
            while (Date.now() < until) { /* burn */ }
        }

        if (faults.error_rate > 0 && Math.random() < faults.error_rate) {
            req.log.error({ event_type: "internal_error" }, "Unhandled internal failure while processing request");
            return res.status(500).json({ error: "Internal server error" });
        }

        next();
    }

    // ------------------------------------------------------------------
    // Health endpoints
    // ------------------------------------------------------------------

    function health(req, res) {
        res.status(200).json({ status: "healthy", service: serviceName, version, pod });
    }

    async function ready(req, res) {
        const checks = {};
        let ok = true;

        if (faults.unready) {
            checks.application = "failing (readiness fault active)";
            ok = false;
        }

        if (pool) {
            try {
                await Promise.race([
                    pool.query("SELECT 1"),
                    new Promise((_, reject) => setTimeout(() => reject(new Error("DB readiness timeout")), 2000)),
                ]);
                checks.database = "ok";
            } catch (error) {
                checks.database = `failing: ${error.message}`;
                ok = false;
            }
        }

        if (!ok) {
            logger.warn({ event_type: "readiness_failed", checks }, "Readiness check failed");
        }

        res.status(ok ? 200 : 503).json({ status: ok ? "ready" : "not_ready", service: serviceName, version, pod, checks });
    }

    function version_(req, res) {
        res.status(200).json({ service: serviceName, version, pod, platform, started_at: startedAt });
    }

    // ------------------------------------------------------------------
    // Fault admin API (only when FAULT_ADMIN_ENABLED=true)
    // ------------------------------------------------------------------

    function registerEndpoints(app) {
        app.get("/health", health);
        app.get("/ready", ready);
        app.get("/version", version_);

        if (!adminEnabled) return;

        app.get("/admin/faults", (req, res) => res.json({ pod, faults }));

        app.put("/admin/faults", (req, res) => {
            const body = req.body || {};
            const candidate = { ...faults };

            for (const key of ["error_rate", "latency_ms", "cpu_burn_ms"]) {
                if (body[key] !== undefined) candidate[key] = Number(body[key]);
            }
            for (const key of ["db_failure", "unready"]) {
                if (body[key] !== undefined) candidate[key] = body[key] === true || toBool(body[key]);
            }

            const errors = validateFaults(candidate);
            if (errors.length) return res.status(400).json({ errors });

            Object.assign(faults, candidate);
            logger.warn({ event_type: "fault_injection_changed", faults }, "Fault injection settings changed");
            return res.json({ pod, faults });
        });

        app.delete("/admin/faults", (req, res) => {
            Object.assign(faults, { error_rate: 0, latency_ms: 0, cpu_burn_ms: 0, db_failure: false, unready: false });
            logger.warn({ event_type: "fault_injection_changed", faults }, "Fault injection cleared");
            return res.json({ pod, faults });
        });
    }

    function logStartup(port) {
        logger.info({
            event_type: "service_started",
            started_at: startedAt,
            port: Number(port),
            faults_active: anyFaultActive(),
            faults,
        }, `${serviceName} ${version} started on port ${port}`);
    }

    return {
        logger,
        version,
        pod,
        faults,
        requestId,
        httpLogger,
        faultMiddleware,
        registerEndpoints,
        logStartup,
        classifyError,
    };
}

module.exports = { createObservability, classifyError, isInfraPath };

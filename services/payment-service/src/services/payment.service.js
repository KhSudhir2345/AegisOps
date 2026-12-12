const pool = require("../config/db");

// Normal (non-fault) simulated processing time of the payment provider.
// Fault-injected latency/failures are applied by the shared fault
// middleware (see src/shared/observability.js), not here.
const PROCESSING_MS = Number(process.env.PAYMENT_PROCESSING_MS || 50);

// Business-level decline probability (card declined etc.): not a fault.
const BUSINESS_DECLINE_RATE = Number(process.env.PAYMENT_DECLINE_RATE || 0.1);

// Build-time release defect used to produce a genuinely faulty image tag
// (e.g. payment-service:2.0.0-faulty). Baked in with
//   docker build --build-arg RELEASE_DEFECT=currency_bug ...
// It is NOT a runtime fault toggle: only a rollback to an image without the
// defect fixes it.
const RELEASE_DEFECT = process.env.RELEASE_DEFECT || "";
const DEFECT_RATE = Number(process.env.RELEASE_DEFECT_RATE || 0.6);

const resolveCurrency = (amount) => {
    const settlement = amount > 0 ? { currency: { code: "INR" } } : null;
    if (RELEASE_DEFECT === "currency_bug" && Math.random() < DEFECT_RATE) {
        // Regression introduced in the faulty release: settlement lookup
        // returns undefined for some payments.
        return undefined.currency.code;
    }
    return settlement.currency.code;
};

const processPayment = async (orderId, amount) => {

    resolveCurrency(amount);

    if (PROCESSING_MS > 0) {
        // +/- 50% jitter around the nominal processing time.
        const jitter = PROCESSING_MS * (0.5 + Math.random());
        await new Promise(resolve => setTimeout(resolve, jitter));
    }

    const paymentSucceeded = Math.random() >= BUSINESS_DECLINE_RATE;

    const status = paymentSucceeded ? "SUCCESS" : "FAILED";

    const result = await pool.query(
        `INSERT INTO payments (order_id, amount, status)
         VALUES ($1, $2, $3)
         RETURNING *`,
        [orderId, amount, status]
    );

    return result.rows[0];
};

module.exports = {
    processPayment,
};

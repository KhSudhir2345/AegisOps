const pool = require("../config/db");

// Service URLs
const USER_SERVICE_URL =
    process.env.USER_SERVICE_URL || "http://user-service:3001";

const PRODUCT_SERVICE_URL =
    process.env.PRODUCT_SERVICE_URL || "http://product-service:3002";

const PAYMENT_SERVICE_URL =
    process.env.PAYMENT_SERVICE_URL || "http://payment-service:3003";

const NOTIFICATION_SERVICE_URL =
    process.env.NOTIFICATION_SERVICE_URL || "http://notification-service:3004";


// Downstream call timeout (Order -> Product/Payment/User/Notification).
const DOWNSTREAM_TIMEOUT_MS = Number(process.env.DOWNSTREAM_TIMEOUT_MS || 5000);


// Error raised when a dependency fails; carries data used by the RCA engine.
const downstreamError = (message, statusCode, downstreamService, eventType, cause) => {
    const error = new Error(message);
    error.statusCode = statusCode;
    error.isDownstream = true;
    error.downstreamService = downstreamService;
    error.eventType = eventType;
    if (cause) error.cause = cause;
    return error;
};


// Common helper to communicate with other services.
// Automatically propagates the correlation ID and classifies failures.
const callService = async (serviceName, url, options = {}, requestId) => {
    let response;

    try {
        response = await fetch(url, {
            ...options,

            headers: {
                ...(options.headers || {}),
                "X-Request-ID": requestId,
            },

            signal: AbortSignal.timeout(DOWNSTREAM_TIMEOUT_MS),
        });
    } catch (error) {
        const timedOut = error.name === "TimeoutError" || error.name === "AbortError";
        throw downstreamError(
            timedOut
                ? `${serviceName} did not respond within ${DOWNSTREAM_TIMEOUT_MS} ms`
                : `${serviceName} could not be reached: ${error.message}`,
            timedOut ? 504 : 503,
            serviceName,
            timedOut ? "downstream_timeout" : "downstream_unreachable",
            error
        );
    }

    let data = null;
    try {
        data = await response.json();
    } catch (error) {
        data = null;
    }

    return {
        status: response.status,
        data,
    };
};


// Create and process an order
const createOrder = async (userId, productId, quantity, requestId, logger = console) => {

    // STEP 1: Validate user
    const userResponse = await callService(
        "user-service",
        `${USER_SERVICE_URL}/users/${userId}`,
        {},
        requestId
    );

    if (userResponse.status === 404) {
        const error = new Error("User does not exist");
        error.statusCode = 404;
        throw error;
    }

    if (userResponse.status !== 200) {
        throw downstreamError(
            `User Service returned HTTP ${userResponse.status}`,
            503, "user-service", "downstream_error"
        );
    }


    // STEP 2: Validate product
    const productResponse = await callService(
        "product-service",
        `${PRODUCT_SERVICE_URL}/products/${productId}`,
        {},
        requestId
    );

    if (productResponse.status === 404) {
        const error = new Error("Product does not exist");
        error.statusCode = 404;
        throw error;
    }

    if (productResponse.status !== 200) {
        throw downstreamError(
            `Product Service returned HTTP ${productResponse.status}`,
            503, "product-service", "downstream_error"
        );
    }

    const product = productResponse.data.product;


    // STEP 3: Check stock availability
    if (product.stock < quantity) {
        const error = new Error("Insufficient product stock");
        error.statusCode = 409;
        throw error;
    }


    // STEP 4: Calculate total amount
    const totalAmount = Number(
        (Number(product.price) * quantity).toFixed(2)
    );


    // STEP 5: Create order with PENDING status
    const orderResult = await pool.query(
        `INSERT INTO orders
         (user_id, product_id, quantity, total_amount, status)
         VALUES ($1, $2, $3, $4, 'PENDING')
         RETURNING *`,
        [userId, productId, quantity, totalAmount]
    );

    const order = orderResult.rows[0];


    // STEP 6: Process payment
    let paymentResponse;

    try {
        paymentResponse = await callService(
            "payment-service",
            `${PAYMENT_SERVICE_URL}/payments`,
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                },
                body: JSON.stringify({
                    orderId: Number(order.id),
                    amount: totalAmount,
                }),
            },
            requestId
        );

    } catch (error) {

        // Payment service could not be reached or timed out
        await pool.query(
            `UPDATE orders
             SET status = 'PAYMENT_ERROR'
             WHERE id = $1`,
            [order.id]
        );

        throw error;
    }


    // STEP 7: Update order based on payment outcome
    let finalStatus;

    if (paymentResponse.status === 201) {
        finalStatus = "CONFIRMED";
    } else if (paymentResponse.status === 402) {
        finalStatus = "FAILED";
    } else {
        finalStatus = "PAYMENT_ERROR";
    }

    if (finalStatus === "PAYMENT_ERROR") {
        await pool.query(
            `UPDATE orders SET status = 'PAYMENT_ERROR' WHERE id = $1`,
            [order.id]
        );

        throw downstreamError(
            `Payment Service returned HTTP ${paymentResponse.status}`,
            502, "payment-service", "downstream_error"
        );
    }

    const updatedOrder = await pool.query(
        `UPDATE orders
         SET status = $1
         WHERE id = $2
         RETURNING *`,
        [finalStatus, order.id]
    );

    const finalOrder = updatedOrder.rows[0];


    // STEP 8: Send notification
    // Notification failure should not undo a successful order.
    try {
        const notificationResponse = await callService(
            "notification-service",
            `${NOTIFICATION_SERVICE_URL}/notifications`,
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                },
                body: JSON.stringify({
                    userId,
                    type: finalStatus === "CONFIRMED"
                        ? "ORDER_CONFIRMATION"
                        : "ORDER_UPDATE",
                    message: `Order ${order.id} status: ${finalStatus}`,
                }),
            },
            requestId
        );

        if (notificationResponse.status >= 500) {
            logger.warn({
                event_type: "downstream_error",
                downstream_service: "notification-service",
                downstream_status: notificationResponse.status,
            }, "Notification could not be delivered; order outcome unaffected");
        }

    } catch (error) {
        logger.warn({
            event_type: error.eventType || "downstream_error",
            downstream_service: "notification-service",
            err: { message: error.message },
        }, "Notification Service communication failed; order outcome unaffected");
    }


    return {
        order: finalOrder,
        payment: paymentResponse.data,
    };
};


// Retrieve an order
const getOrder = async (orderId) => {
    const result = await pool.query(
        `SELECT * FROM orders WHERE id = $1`,
        [orderId]
    );

    return result.rows[0] || null;
};


module.exports = {
    createOrder,
    getOrder,
};

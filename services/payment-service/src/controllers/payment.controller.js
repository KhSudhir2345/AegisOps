const { classifyError } = require("../shared/observability");
const pool = require("../config/db");
const { processPayment } = require("../services/payment.service");

const createPayment = async (req, res) => {
    try {
        const { orderId, amount } = req.body;

        if (!Number.isInteger(orderId) || orderId <= 0) {
            return res.status(400).json({
                error: "Valid orderId is required",
            });
        }

        if (
            typeof amount !== "number" ||
            !Number.isFinite(amount) ||
            amount <= 0
        ) {
            return res.status(400).json({
                error: "Amount must be a positive number",
            });
        }

        const payment = await processPayment(orderId, amount);

        if (payment.status === "FAILED") {
            req.log.info({ event_type: "payment_declined", order_id: orderId }, "Payment declined");
            return res.status(402).json({
                message: "Payment declined",
                payment,
            });
        }

        return res.status(201).json({
            message: "Payment processed successfully",
            payment,
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Payment processing error:");

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};

const getPayment = async (req, res) => {
    try {
        const { id } = req.params;

        if (!/^[1-9]\d*$/.test(id)) {
            return res.status(400).json({
                error: "Invalid payment ID",
            });
        }

        const result = await pool.query(
            "SELECT * FROM payments WHERE id = $1",
            [id]
        );

        if (result.rows.length === 0) {
            return res.status(404).json({
                error: "Payment not found",
            });
        }

        return res.status(200).json({
            payment: result.rows[0],
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Error retrieving payment:");

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};

module.exports = {
    createPayment,
    getPayment,
};

const { classifyError } = require("../shared/observability");
const {
    createOrder: createOrderService,
    getOrder,
} = require("../services/order.service");


// Create an order
const createOrder = async (req, res) => {
    try {
        const { userId, productId, quantity } = req.body;

        // Input validation
        if (!Number.isInteger(userId) || userId <= 0) {
            return res.status(400).json({
                error: "Valid userId is required",
            });
        }

        if (!Number.isInteger(productId) || productId <= 0) {
            return res.status(400).json({
                error: "Valid productId is required",
            });
        }

        if (!Number.isInteger(quantity) || quantity <= 0) {
            return res.status(400).json({
                error: "Quantity must be a positive integer",
            });
        }

        const result = await createOrderService(
            userId,
            productId,
            quantity,
            req.id,
            req.log
        );

        const statusCode =
            result.order.status === "CONFIRMED" ? 201 : 409;

        return res.status(statusCode).json({
            message: "Order processing completed",
            ...result,
        });

    } catch (error) {
        const statusCode = error.statusCode || 500;

        const logFields = {
            event_type: error.eventType || classifyError(error),
            err: { message: error.message, code: error.code },
        };
        if (error.downstreamService) logFields.downstream_service = error.downstreamService;

        if (statusCode >= 500) {
            req.log.error(logFields, "Order creation failed");
        } else {
            req.log.warn(logFields, "Order rejected");
        }

        return res.status(statusCode).json({
            error: error.message || "Internal server error",
        });
    }
};


// Retrieve an order
const getOrderById = async (req, res) => {
    try {
        const { id } = req.params;

        if (!/^[1-9]\d*$/.test(id)) {
            return res.status(400).json({
                error: "Invalid order ID",
            });
        }

        const order = await getOrder(id);

        if (!order) {
            return res.status(404).json({
                error: "Order not found",
            });
        }

        return res.status(200).json({
            order,
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Error retrieving order");

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};


module.exports = {
    createOrder,
    getOrderById,
};

const { classifyError } = require("../shared/observability");
const pool = require("../config/db");
const {
    sendNotification,
} = require("../services/notification.service");

// Create a notification
const createNotification = async (req, res) => {
    try {
        const { userId, type, message } = req.body;

        if (!Number.isInteger(userId) || userId <= 0) {
            return res.status(400).json({
                error: "Valid userId is required",
            });
        }

        if (
            typeof type !== "string" ||
            !type.trim() ||
            type.length > 50
        ) {
            return res.status(400).json({
                error: "Valid notification type is required",
            });
        }

        if (
            typeof message !== "string" ||
            !message.trim()
        ) {
            return res.status(400).json({
                error: "Notification message is required",
            });
        }

        const notification = await sendNotification(
            userId,
            type.trim(),
            message.trim()
        );

        return res.status(201).json({
            message: "Notification sent successfully",
            notification,
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Notification error:");

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};


// Retrieve all notifications
const getNotifications = async (req, res) => {
    try {
        const result = await pool.query(
            `SELECT * FROM notifications ORDER BY id DESC`
        );

        return res.status(200).json({
            count: result.rows.length,
            notifications: result.rows,
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Error retrieving notifications:");

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};


// Retrieve a notification by ID
const getNotificationById = async (req, res) => {
    try {
        const { id } = req.params;

        if (!/^[1-9]\d*$/.test(id)) {
            return res.status(400).json({
                error: "Invalid notification ID",
            });
        }

        const result = await pool.query(
            `SELECT * FROM notifications WHERE id = $1`,
            [id]
        );

        if (result.rows.length === 0) {
            return res.status(404).json({
                error: "Notification not found",
            });
        }

        return res.status(200).json({
            notification: result.rows[0],
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Error retrieving notification:");

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};


module.exports = {
    createNotification,
    getNotifications,
    getNotificationById,
};

const express = require("express");

const router = express.Router();

const {
    createNotification,
    getNotifications,
    getNotificationById,
} = require("../controllers/notification.controller");

router.post("/", createNotification);

router.get("/", getNotifications);

router.get("/:id", getNotificationById);

module.exports = router;

const pool = require("../config/db");

const sendNotification = async (userId, type, message) => {

    // Simulate notification delivery
    const result = await pool.query(
        `INSERT INTO notifications (user_id, type, message, status)
         VALUES ($1, $2, $3, $4)
         RETURNING *`,
        [userId, type, message, "SENT"]
    );

    return result.rows[0];
};

module.exports = {
    sendNotification,
};

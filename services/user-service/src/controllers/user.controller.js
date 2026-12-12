const { classifyError } = require("../shared/observability");
const pool = require("../config/db");

// Register a new user
const createUser = async (req, res) => {
    try {
        const { name, email } = req.body;

        // Basic validation
        if (!name || !email) {
            return res.status(400).json({
                error: "Name and email are required",
            });
        }

        // Insert user into PostgreSQL
        const result = await pool.query(
            `INSERT INTO users (name, email)
             VALUES ($1, $2)
             RETURNING id, name, email, created_at`,
            [name, email]
        );

        return res.status(201).json({
            message: "User created successfully",
            user: result.rows[0],
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Error creating user:");

        if (error.code === "23505") {
            return res.status(409).json({
                error: "Email already exists",
            });
        }

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};

// Retrieve a user by ID
const getUser = async (req, res) => {
    try {
        const { id } = req.params;

        if (!/^[1-9]\d*$/.test(id)) {
            return res.status(400).json({
                error: "Invalid user ID",
            });
        }

        const result = await pool.query(
            `SELECT id, name, email, created_at
             FROM users
             WHERE id = $1`,
            [id]
        );

        if (result.rows.length === 0) {
            return res.status(404).json({
                error: "User not found",
            });
        }

        return res.status(200).json({
            user: result.rows[0],
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Error retrieving user:");

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};

module.exports = {
    createUser,
    getUser,
};

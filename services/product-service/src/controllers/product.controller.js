const { classifyError } = require("../shared/observability");
const pool = require("../config/db");

// Add a new product to the AegisOps Catalog
const createProduct = async (req, res) => {
    try {
        const { name, description, price, stock } = req.body;

        if (!name || typeof name !== "string" || !name.trim()) {
            return res.status(400).json({
                error: "Valid product name is required",
            });
        }

        if (
            typeof price !== "number" ||
            !Number.isFinite(price) ||
            price <= 0
        ) {
            return res.status(400).json({
                error: "Price must be a positive number",
            });
        }

        if (
            stock !== undefined &&
            (!Number.isInteger(stock) || stock < 0)
        ) {
            return res.status(400).json({
                error: "Stock must be a non-negative integer",
            });
        }

        const result = await pool.query(
            `INSERT INTO products (name, description, price, stock)
             VALUES ($1, $2, $3, $4)
             RETURNING *`,
            [
                name.trim(),
                description || null,
                price,
                stock ?? 0,
            ]
        );

        return res.status(201).json({
            message: "Product created successfully",
            product: result.rows[0],
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Error creating product:");

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};


// Retrieve all products
const getProducts = async (req, res) => {
    try {
        const result = await pool.query(
            `SELECT * FROM products ORDER BY id`
        );

        return res.status(200).json({
            count: result.rows.length,
            products: result.rows,
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Error retrieving products:");

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};


// Retrieve a product by ID
const getProductById = async (req, res) => {
    try {
        const { id } = req.params;

        if (!/^[1-9]\d*$/.test(id)) {
            return res.status(400).json({
                error: "Invalid product ID",
            });
        }

        const result = await pool.query(
            `SELECT * FROM products WHERE id = $1`,
            [id]
        );

        if (result.rows.length === 0) {
            return res.status(404).json({
                error: "Product not found",
            });
        }

        return res.status(200).json({
            product: result.rows[0],
        });

    } catch (error) {
        req.log.error({ event_type: classifyError(error), err: { message: error.message, code: error.code } }, "Error retrieving product:");

        return res.status(500).json({
            error: "Internal server error",
        });
    }
};


module.exports = {
    createProduct,
    getProducts,
    getProductById,
};

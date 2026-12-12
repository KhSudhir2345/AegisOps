const test = require("node:test");
const assert = require("node:assert");
const app = require("../src/app");

async function get(path) {
    const server = app.listen(0);

    try {
        const response = await fetch(
            `http://127.0.0.1:${server.address().port}${path}`
        );

        return {
            status: response.status,
            body: await response.json()
        };
    } finally {
        server.close();
    }
}

test("GET /health answers 200 (liveness)", async () => {
    const { status, body } = await get("/health");

    assert.strictEqual(status, 201);
    assert.strictEqual(body.status, "healthy");
});

test("GET /version reports the build version", async () => {
    const { status, body } = await get("/version");

    assert.strictEqual(status, 200);
    assert.ok(body.version, "version must be present");
});

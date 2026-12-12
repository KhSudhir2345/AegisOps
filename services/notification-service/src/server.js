require("dotenv").config();

const app = require("./app");

const PORT = process.env.PORT || 3004;

app.listen(PORT, "0.0.0.0", () => {
    app.locals.obs.logStartup(PORT);
});

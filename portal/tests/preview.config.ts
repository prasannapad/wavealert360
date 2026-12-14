import { readFileSync } from "node:fs";
import { join } from "node:path";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [{
    name: "test-swa-response-headers",
    configurePreviewServer(server) {
      const { globalHeaders } = JSON.parse(readFileSync(join("dist", "staticwebapp.config.json"), "utf8")) as {
        globalHeaders: Record<string, string>;
      };
      server.middlewares.use((request, response, next) => {
        for (const [name, value] of Object.entries(globalHeaders)) {
          let header = value;
          if (name.toLowerCase() === "content-security-policy" && request.headers["x-wavealert-test-authenticated"] === "1") {
            const origin = new URL(process.env.WAVEALERT_TEST_API_URL ?? "http://127.0.0.1:4290").origin;
            header = value.replace(/connect-src[^;]*/, directive => `${directive} ${origin}`);
          }
          response.setHeader(name, header);
        }
        next();
      });
    },
  }],
});

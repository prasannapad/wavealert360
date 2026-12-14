import { defineConfig } from "@playwright/test";
import { resolve } from "node:path";

const channel = process.env.PLAYWRIGHT_BROWSER_CHANNEL ?? process.env.PLAYWRIGHT_CHANNEL ??
  (process.env.CI ? "chromium" : process.platform === "win32" ? "msedge" : "chromium");
const built = process.env.PORTAL_TEST_BUILT === "1";
if (built && process.env.PORTAL_URL) throw new Error("Unset PORTAL_URL: built verification must start its own candidate preview server.");
const mode = process.env.PORTAL_URL ? "deployed" : built ? "application" : "workspace";
const reports = resolve("..", ".test-results", `browser-${mode}`);

export default defineConfig({
  testDir: "./tests",
  workers: 1,
  outputDir: resolve(reports, "artifacts"),
  reporter: [
    ["list"],
    ["junit", { outputFile: resolve(reports, "junit.xml") }],
    ["html", { outputFolder: resolve(reports, "html"), open: "never" }],
  ],
  use: {
    channel: !channel || channel === "chromium" ? undefined : channel,
    launchOptions: process.env.PLAYWRIGHT_EXECUTABLE_PATH ? { executablePath: process.env.PLAYWRIGHT_EXECUTABLE_PATH } : undefined,
    screenshot: "only-on-failure",
  },
  webServer: process.env.PORTAL_URL ? undefined : {
    command: built
      ? "npm exec vite -- preview --config tests/preview.config.ts --host 127.0.0.1 --port 4280 --strictPort"
      : "npm run dev -- --strictPort",
    url: "http://127.0.0.1:4280",
    reuseExistingServer: false,
    timeout: 30000,
  },
});

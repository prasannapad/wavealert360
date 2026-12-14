import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    environment: "jsdom",
    include: ["tests/unit/**/*.test.ts"],
    reporters: ["default", "junit"],
    outputFile: { junit: "../.test-results/frontend-unit.xml" },
    restoreMocks: true,
    clearMocks: true,
    coverage: {
      provider: "v8",
      include: ["src/**/*.ts"],
      reporter: ["text", "json", "json-summary", "html", "lcov"],
      reportsDirectory: "../.test-results/frontend-coverage",
      thresholds: { perFile: true, lines: 95, branches: 95, functions: 95, statements: 95 },
    },
  },
});

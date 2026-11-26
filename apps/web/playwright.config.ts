import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  fullyParallel: false,
  timeout: 60_000,
  use: {
    baseURL: process.env.AXIOM_TEST_WEB_URL ?? "http://127.0.0.1:3000",
    acceptDownloads: true,
    trace: "retain-on-failure",
    launchOptions: process.env.AXIOM_CHROME_EXECUTABLE ? { executablePath: process.env.AXIOM_CHROME_EXECUTABLE } : {},
  },
});

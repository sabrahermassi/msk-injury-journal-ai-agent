import { defineConfig, devices } from "@playwright/test";

// The browser test. It starts its own web server on its own port, so it never opens the app you have running.
const url = "http://127.0.0.1:5199";

export default defineConfig({
  testDir: "e2e",
  forbidOnly: true, // a forgotten test.only would silently skip the rest
  use: { baseURL: url },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: { command: "npm run dev -- --host 127.0.0.1 --port 5199 --strictPort", url, reuseExistingServer: false },
});

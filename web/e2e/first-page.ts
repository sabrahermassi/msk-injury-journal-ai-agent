import type { Page } from "@playwright/test";

// The app opens on Your progress, for someone who is logged in: these answer its calls.
// Register after a catch-all route; later routes win.
export async function answerToday(page: Page) {
  await page.route("**/api/auth/me", (route) => route.fulfill({ json: { email: "name@example.com" } }));
  await page.route("**/api/journal/timeline", (route) => route.fulfill({ json: [] }));
  await page.route(/\/api\/journal\/summary(\?|$)/, (route) => route.fulfill({ json: { injuries: [] } }));
  await page.route("**/api/journal", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/facts", (route) => route.fulfill({ json: { facts: [] } }));
}

export async function openAsk(page: Page) {
  await page.goto("/");
  await page.getByRole("button", { name: "Ask your journal" }).click();
}

import type { Page } from "@playwright/test";

// The app opens on Today: these answer its calls. Register after a catch-all route; a test's own routes, added later, win.
export async function answerToday(page: Page) {
  await page.route("**/api/journal/timeline", (route) => route.fulfill({ json: [] }));
  await page.route(/\/api\/journal\/summary(\?|$)/, (route) => route.fulfill({ json: { injuries: [] } }));
  await page.route("**/api/journal", (route) => route.fulfill({ json: [] }));
}

export async function openAsk(page: Page) {
  await page.goto("/");
  await page.getByRole("button", { name: "Ask your journal" }).click();
}

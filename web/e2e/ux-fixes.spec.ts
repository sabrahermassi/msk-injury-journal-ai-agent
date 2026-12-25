import { expect, test, type Page } from "@playwright/test";
import { answerToday, openAsk } from "./first-page.ts";

// Made-up answers: no Python, no database, no model.
const NOTE = { id: 7, text: "Made-up knee note.", body_part: "knee", severity: 3, note_date: "2024-03-05", score: null };
const done = (extra: object) => ({
  type: "done", answer: "", stop_reason: "answered", model_calls: 1, seconds: 1, pending: null, citations: [], ...extra,
});

async function fakes(page: Page, notes: object[] = [NOTE]) {
  await page.route("**/api/**", (route) => route.abort());
  await answerToday(page);
  await page.route("**/api/journal", (route) => route.fulfill({ json: notes }));
  await page.route("**/api/journal/body-parts", (route) => route.fulfill({ json: ["knee"] }));
  await page.route("**/api/documents", (route) => route.fulfill({ json: { documents: [] } }));
  await page.route("**/api/notes/7", (route) => route.fulfill({ json: NOTE }));
}

const answer = (page: Page, event: object) =>
  page.route("**/api/agent/stream", (route) => route.fulfill({ contentType: "text/event-stream", body: `data: ${JSON.stringify(event)}\n\n` }));

async function ask(page: Page) {
  await openAsk(page);
  const box = page.getByPlaceholder("Ask about your injuries");
  await box.fill("when did I last hurt my back");
  await box.press("Enter");
}

test("an older note can be corrected where it is listed", async ({ page }) => {
  await fakes(page);
  const sent: unknown[] = [];
  await page.route("**/api/notes/7/fields", async (route) => {
    sent.push(route.request().postDataJSON());
    await page.route("**/api/journal", (later) => later.fulfill({ json: [{ ...NOTE, severity: 6 }] }));
    return route.fulfill({ json: {} });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByRole("button", { name: "Edit" }).click();
  await page.getByRole("combobox", { name: "Severity" }).selectOption("6");
  await page.getByRole("button", { name: "Save fixes" }).click();
  await expect(page.getByRole("button", { name: "Save fixes" })).toHaveCount(0);
  await expect(page.locator(".results .pill:visible")).toHaveText("6 / 10");
  expect(sent).toEqual([{ body_part: "knee", severity: 6, note_date: "2024-03-05" }]);
});

test("with no notes yet, the first page has a button to write one", async ({ page }) => {
  await fakes(page, []);
  await page.setViewportSize({ width: 390, height: 800 });
  await page.goto("/");
  await page.getByRole("button", { name: "Write your first note" }).click();
  await expect(page.getByRole("heading", { name: "Add a note" })).toBeVisible();
});

test("a query is asked in plain words, and the query itself is folded away", async ({ page }) => {
  await fakes(page);
  await answer(page, done({
    stop_reason: "needs_confirmation",
    pending: { key: "22222222-2222-4222-8222-222222222222", tool: "askDatabase", arguments: {},
      card: { title: "Look up your notes about back?", text: "SELECT 1", action: "Look it up" } },
  }));
  await ask(page);
  await expect(page.getByRole("button", { name: "Look it up" })).toBeVisible();
  await expect(page.getByText("SELECT 1")).toBeHidden();
  await page.getByText("Show the query").click();
  await expect(page.getByText("SELECT 1")).toBeVisible();
});

test("an answer that failed its checks leads to a search for the same words", async ({ page }) => {
  await fakes(page);
  await answer(page, done({ answer: "Made-up refusal.", stop_reason: "failed_check" }));
  await ask(page);
  await expect(page.getByText("stopped: the answer failed the checks")).toHaveCount(0);
  await page.getByRole("button", { name: "Search your journal for this" }).click();
  await expect(page.getByRole("searchbox").filter({ visible: true })).toHaveValue("when did I last hurt my back");
  await expect(page.locator(".results .note-text").filter({ visible: true })).toHaveText("Made-up knee note.");
});

test("after saving, Looks right is the main choice until a field changes", async ({ page }) => {
  await fakes(page);
  await page.route("**/api/notes", (route) => route.fulfill({ json: { note_id: 7, created: true } }));
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByRole("textbox", { name: "New note" }).fill("Made-up note.");
  await page.getByRole("button", { name: "Save note" }).click();
  await expect(page.getByRole("button", { name: "Looks right" })).not.toHaveClass("secondary");
  await expect(page.getByRole("button", { name: "Save fixes" })).toBeDisabled();
  await page.getByRole("combobox", { name: "Severity" }).selectOption("6");
  await expect(page.getByRole("button", { name: "Looks right" })).toHaveClass("secondary");
  await expect(page.getByRole("button", { name: "Save fixes" })).toBeEnabled();
});

test("Search lists the latest notes before any search, and again after an empty one", async ({ page }) => {
  await fakes(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Search your journal" }).click();
  const latest = page.getByRole("heading", { name: "Your latest entries" });
  await expect(latest).toBeVisible();
  await page.getByRole("searchbox").filter({ visible: true }).fill("knee");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(latest).toHaveCount(0);
  await page.getByRole("searchbox").filter({ visible: true }).fill("");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(latest).toBeVisible();
});

async function openSearch(page: Page) {
  await page.goto("/");
  await page.getByRole("button", { name: "Search your journal" }).click();
}

const rows = (page: Page) => page.locator(".results .note-text").filter({ visible: true });

test("an edit in the search results runs that search again", async ({ page }) => {
  await fakes(page);
  await page.route("**/api/notes/7/fields", async (route) => {
    await page.route("**/api/journal", (later) => later.fulfill({ json: [] })); // it no longer matches
    return route.fulfill({ json: {} });
  });
  await openSearch(page);
  await page.getByRole("searchbox").filter({ visible: true }).fill("knee");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.getByRole("button", { name: "Edit" }).click();
  await page.getByRole("combobox", { name: "Severity" }).selectOption("6");
  await page.getByRole("button", { name: "Save fixes" }).click();
  await expect(page.getByText("No notes or documents match this search.")).toBeVisible();
});

test("a save that finishes after its form is closed still reloads the list", async ({ page }) => {
  await fakes(page);
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/api/notes/7/fields", async (route) => {
    await held;
    await page.route("**/api/journal", (later) => later.fulfill({ json: [{ ...NOTE, severity: 6 }] }));
    return route.fulfill({ json: {} });
  });
  await openSearch(page);
  const edit = page.getByRole("button", { name: "Edit" });
  await edit.click();
  await page.getByRole("combobox", { name: "Severity" }).selectOption("6");
  await page.getByRole("button", { name: "Save fixes" }).click();
  await edit.click(); // a second click closes the form
  await expect(page.getByRole("button", { name: "Saving…" })).toHaveCount(0);
  release();
  await expect(page.locator(".results .pill:visible")).toHaveText("6 / 10");
});

test("a failed edit says so and keeps what you typed", async ({ page }) => {
  await fakes(page);
  await page.route("**/api/notes/7/fields", (route) => route.fulfill({ status: 503, json: { error: "Made-up outage." } }));
  await openSearch(page);
  await page.getByRole("button", { name: "Edit" }).click();
  await page.getByRole("combobox", { name: "Severity" }).selectOption("6");
  await page.getByRole("button", { name: "Save fixes" }).click();
  await expect(page.getByText("Made-up outage.")).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Severity" })).toHaveValue("6");
});

test("editing the note just saved, in the list, closes its check form", async ({ page }) => {
  await fakes(page);
  await page.route("**/api/notes", (route) => route.fulfill({ json: { note_id: 7, created: true } }));
  await page.route("**/api/notes/7/fields", (route) => route.fulfill({ json: {} }));
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByRole("textbox", { name: "New note" }).fill("Made-up note.");
  await page.getByRole("button", { name: "Save note" }).click();
  await expect(page.getByRole("button", { name: "Looks right" })).toBeVisible();
  await page.getByRole("button", { name: "Edit" }).click();
  const inList = page.locator(".results .confirm");
  await inList.getByRole("combobox", { name: "Severity" }).selectOption("6");
  await inList.getByRole("button", { name: "Save fixes" }).click();
  await expect(page.getByRole("button", { name: "Looks right" })).toHaveCount(0);
});

test("View all drops an earlier search", async ({ page }) => {
  await fakes(page);
  await openSearch(page);
  await page.getByRole("searchbox").filter({ visible: true }).fill("knee");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(rows(page)).toHaveCount(1);
  await page.getByRole("button", { name: "Your progress" }).click();
  await page.getByRole("button", { name: "View all" }).click();
  await expect(page.getByRole("heading", { name: "Your latest entries" })).toBeVisible();
  await expect(page.getByRole("searchbox").filter({ visible: true })).toHaveValue("");
});

test("Search with nothing saved says so", async ({ page }) => {
  await fakes(page, []);
  await openSearch(page);
  await expect(page.getByText("No entries yet. Add one with New entry.")).toBeVisible();
});

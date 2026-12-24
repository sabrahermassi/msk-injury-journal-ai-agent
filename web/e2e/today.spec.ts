import { expect, test, type Page } from "@playwright/test";
import { answerToday, openAsk } from "./first-page.ts";

// The API is answered here with made-up data: no Python, no database, no model.
const note = (id: number, text: string) => ({ id, text, body_part: "knee", severity: 3, note_date: `2024-03-0${id}`, score: null });
const injury = (body_part: string | null, note_count: number) => ({
  body_part, note_count, first_date: null, last_date: null, highest_severity: null, latest_severity: null,
  pain_change: null, notes: [], documents: [],
});

async function answerEverything(page: Page) {
  await page.route("**/api/**", (route) => route.abort());
  await page.route("**/api/documents", (route) => route.fulfill({ json: { documents: [] } }));
  await answerToday(page);
}

test("the app opens on Today, with the newest notes and the counts", async ({ page }) => {
  await answerEverything(page);
  const notes = [6, 5, 4, 3, 2, 1].map((id) => note(id, `March ${id}, 2024. Made-up note ${id}.`));
  await page.route("**/api/journal", (route) => route.fulfill({ json: notes }));
  await page.route(/\/api\/journal\/summary(\?|$)/, (route) =>
    route.fulfill({ json: { injuries: [injury("knee", 5), injury(null, 1)] } }),
  );
  await page.clock.setFixedTime(new Date(2024, 2, 7, 9, 0));
  await page.goto("/");

  await expect(page.getByRole("heading", { name: "Good morning" })).toBeVisible();
  // five at most, and without the date the note starts with
  await expect(page.locator(".recent .note-text")).toHaveText([6, 5, 4, 3, 2].map((id) => `Made-up note ${id}.`));
  await expect(page.locator(".page:not([hidden]) .record dd")).toHaveText(["6", "1", "0"]); // notes, body parts, PDFs
  await expect(page.locator(".page:not([hidden]) .rail li")).toHaveText(["Knee · 5 notes"]);
});

test("an example question fills the box and sends nothing", async ({ page }) => {
  await answerEverything(page);
  let asked = 0;
  await page.route("**/api/agent/stream", (route) => {
    asked += 1;
    return route.abort();
  });
  await openAsk(page);
  await page.getByRole("button", { name: "How many notes did I write?" }).click();

  const box = page.getByPlaceholder("Ask about your injuries");
  await expect(box).toHaveValue("How many notes did I write?");
  await expect(box).toBeFocused();
  expect(asked).toBe(0);
});

test("a note with no saved date keeps the date written in it", async ({ page }) => {
  await answerEverything(page);
  const undated = { ...note(1, "March 1, 2024. Made-up note."), note_date: null };
  await page.route("**/api/journal", (route) => route.fulfill({ json: [undated] }));
  await page.goto("/");

  await expect(page.locator(".recent .note-text")).toHaveText("March 1, 2024. Made-up note.");
});

test("a date that is part of a sentence, or is another day, stays in the note", async ({ page }) => {
  await answerEverything(page);
  const texts = ["March 2, 2024 was a made-up day.", "March 9, 2024. Made-up note."];
  await page.route("**/api/journal", (route) => route.fulfill({ json: [note(2, texts[0]), note(1, texts[1])] }));
  await page.goto("/");

  await expect(page.locator(".recent .note-text")).toHaveText(texts);
});

test("a repeated date with no full stop after it is hidden too", async ({ page }) => {
  await answerEverything(page);
  await page.route("**/api/journal", (route) => route.fulfill({ json: [note(1, "March 1, 2024 Made-up note.")] }));
  await page.goto("/");

  await expect(page.locator(".recent .note-text")).toHaveText("Made-up note.");
});

test("View all opens New entry, and a recent row opens its own note", async ({ page }) => {
  await answerEverything(page);
  await page.route("**/api/journal", (route) => route.fulfill({ json: [note(1, "March 1, 2024. Made-up note.")] }));
  await page.goto("/");
  const row = page.locator(".recent button");
  await row.click();
  await expect(row).toHaveAttribute("aria-expanded", "true");
  await expect(row.locator(".note-text")).toHaveText("March 1, 2024. Made-up note.");
  await row.click();
  await expect(row.locator(".note-text")).toHaveText("Made-up note.");

  await page.getByRole("button", { name: "View all" }).click();
  await expect(page.getByRole("heading", { name: "Latest notes" })).toBeVisible();
});

test("half-typed PDF corrections and a draft note are still there after another page", async ({ page }) => {
  await answerEverything(page);
  const saved = {
    id: 1, title: "made-up.pdf", page_count: 1, doc_date: "2024-03-01", doctor: null, clinic: null, diagnosis: null,
    medications: null, follow_ups: null, body_part: "knee", doc_type: "report",
  };
  await page.route("**/api/documents", (route) => route.fulfill({ json: { documents: [saved] } }));
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByLabel("New note").fill("Made-up draft.");
  await page.getByRole("button", { name: "Upload a PDF" }).click();
  await page.getByRole("button", { name: "Check fields" }).click();
  await page.getByLabel("Doctor").fill("Dr. Made-up");

  await page.getByRole("button", { name: "Write a note" }).click();
  await page.getByRole("navigation").getByRole("button", { name: "Today" }).click();
  await page.getByRole("button", { name: "New entry" }).click();
  await expect(page.getByLabel("New note")).toHaveValue("Made-up draft.");
  await page.getByRole("button", { name: "Upload a PDF" }).click();
  await expect(page.getByLabel("Doctor")).toHaveValue("Dr. Made-up");
});

test("an upload started on New entry goes on while another page is shown", async ({ page }) => {
  await answerEverything(page);
  let answer = () => {};
  const held = new Promise<void>((resolve) => (answer = resolve));
  await page.route("**/api/documents", async (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: { documents: [] } });
    await held;
    return route.fulfill({ status: 400, json: { error: "Made-up refusal." } });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByRole("button", { name: "Upload a PDF" }).click();
  await page.locator(".file-input").setInputFiles({ name: "made-up.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF") });

  await page.getByRole("navigation").getByRole("button", { name: "Today" }).click();
  answer();
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByRole("button", { name: "Upload a PDF" }).click();
  await expect(page.locator(".upload-status")).toContainText("Made-up refusal.");
});

test("Today says what failed, and Try again loads it", async ({ page }) => {
  await answerEverything(page);
  let working = false;
  await page.route("**/api/journal", (route) =>
    working ? route.fulfill({ json: [note(1, "Made-up note.")] }) : route.fulfill({ status: 503, json: { error: "No database." } }),
  );
  await page.goto("/");
  await expect(page.getByRole("alert")).toContainText("No database.");

  working = true;
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.locator(".recent .note-text")).toHaveText("Made-up note.");
});

test("the counts update after a note is deleted", async ({ page }) => {
  await answerEverything(page);
  let count = 2;
  await page.route(/\/api\/journal\/summary(\?|$)/, (route) => route.fulfill({ json: { injuries: [injury("knee", count)] } }));
  await page.route("**/api/journal", (route) => route.fulfill({ json: [note(1, "Made-up note.")] }));
  await page.route("**/api/notes/1", (route) => {
    count = 1;
    return route.fulfill({ status: 204 });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  const notes = page.locator(".page:not([hidden]) .record dd").first();
  await expect(notes).toHaveText("2");

  await page.getByRole("button", { name: "Delete this note" }).click();
  await page.getByRole("button", { name: "Yes, delete" }).click();
  await expect(notes).toHaveText("1");
});

test("the counts on Ask update after a note is saved there", async ({ page }) => {
  await answerEverything(page);
  let count = 1;
  await page.route(/\/api\/journal\/summary(\?|$)/, (route) => route.fulfill({ json: { injuries: [injury("knee", count)] } }));
  const done = {
    type: "done", answer: "", stop_reason: "needs_confirmation", model_calls: 1, seconds: 1, citations: [],
    pending: { key: "22222222-2222-4222-8222-222222222222", tool: "addNote", arguments: {}, card: { title: "Save this note?", text: "Made-up note.", action: "Save" } },
  };
  await page.route("**/api/agent/stream", (route) => route.fulfill({ contentType: "text/event-stream", body: `data: ${JSON.stringify(done)}\n\n` }));
  await page.route("**/api/agent/confirm", (route) => {
    count = 2;
    return route.fulfill({ json: { message: "Saved.", outcome: "ran" } });
  });
  await openAsk(page);
  const notes = page.locator(".page:not([hidden]) .record dd").first();
  await expect(notes).toHaveText("1");

  await page.getByPlaceholder("Ask about your injuries").fill("Add a note: made-up note.");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(notes).toHaveText("2");
});

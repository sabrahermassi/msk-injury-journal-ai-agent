import { expect, test, type Page } from "@playwright/test";
import { answerToday, openAsk } from "./first-page.ts";

// The API is answered here with made-up data: no Python, no database, no model.
const note = (id: number) => ({ id, text: `Made-up note ${id}.`, body_part: "knee", severity: 3, note_date: `2024-03-0${id}`, score: null });
const pdf = (id: number) => ({
  id, title: `made-up-${id}.pdf`, page_count: 1, doc_date: `2024-03-0${id}`, doctor: null, clinic: null, diagnosis: null,
  medications: null, follow_ups: null, body_part: "knee", doc_type: "report",
});

async function answerEverything(page: Page) {
  await page.route("**/api/**", (route) => route.abort());
  await page.route("**/api/documents", (route) => route.fulfill({ json: { documents: [] } }));
  await page.route("**/api/journal/body-parts", (route) => route.fulfill({ json: ["knee"] }));
  await answerToday(page);
}

test("a PDF is deleted only after the second click, and stays when the delete fails", async ({ page }) => {
  await answerEverything(page);
  await page.route("**/api/documents", (route) => route.fulfill({ json: { documents: [pdf(2), pdf(1)] } }));
  const refusal = "This PDF was not deleted, because its file could not be removed. Try again.";
  let calls = 0;
  await page.route("**/api/documents/2", (route) => {
    calls += 1;
    return calls === 1 ? route.fulfill({ status: 503, json: { error: refusal } }) : route.fulfill({ status: 204 });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByRole("button", { name: "Upload a PDF" }).click();

  await page.getByRole("button", { name: "Delete this PDF" }).first().dblclick(); // a double click never confirms
  await expect(page.getByText("Delete this PDF? You can't undo this.")).toBeVisible();
  expect(calls).toBe(0);
  await page.getByRole("button", { name: "Yes, delete" }).click();
  await expect(page.getByRole("alert")).toHaveText(refusal);
  await expect(page.getByText("made-up-2.pdf")).toBeVisible();

  await page.getByRole("button", { name: "Yes, delete" }).click();
  await expect(page.getByText("made-up-2.pdf")).toHaveCount(0);
  await expect(page.getByText("made-up-1.pdf")).toBeVisible();
});

test("a deleted note leaves the results, and the counts load again", async ({ page }) => {
  await answerEverything(page);
  let counts = 0;
  await page.route(/\/api\/journal\/summary(\?|$)/, (route) => {
    counts += 1;
    return route.fulfill({ json: { injuries: [] } });
  });
  await page.route("**/api/journal", (route) => route.fulfill({ json: [note(2), note(1)] }));
  // already gone
  await page.route("**/api/notes/2", (route) => route.fulfill({ status: 404, json: { error: "Note not found." } }));
  await page.goto("/");
  await page.getByRole("navigation").getByRole("button", { name: "Search" }).click();
  await page.getByRole("combobox", { name: "Body part" }).selectOption("knee");
  await page.locator(".search").getByRole("button", { name: "Search" }).click();
  await page.getByRole("button", { name: "Delete this note" }).first().click();
  await expect(page.getByRole("button", { name: "Cancel" })).toBeFocused();
  const before = counts;
  await page.getByRole("button", { name: "Yes, delete" }).click();
  await expect(page.locator(".results .note-text")).toHaveText(["Made-up note 1."]);
  await expect.poll(() => counts).toBeGreaterThan(before);
});

test("a note deleted on New entry is gone from the Search results too", async ({ page }) => {
  await answerEverything(page);
  let notes = [note(2), note(1)];
  await page.route("**/api/journal", (route) => route.fulfill({ json: notes }));
  await page.route("**/api/notes/2", (route) => {
    notes = [note(1)];
    return route.fulfill({ status: 204 });
  });
  await page.goto("/");
  await page.getByRole("navigation").getByRole("button", { name: "Search" }).click();
  await page.getByRole("combobox", { name: "Body part" }).selectOption("knee");
  await page.locator(".search").getByRole("button", { name: "Search" }).click();
  await expect(page.locator(".results .note-text")).toHaveText(["Made-up note 2.", "Made-up note 1."]);

  await page.getByRole("button", { name: "New entry" }).click();
  const latest = page.locator(".page:not([hidden]) .results .note-text");
  await expect(latest).toHaveText(["Made-up note 2.", "Made-up note 1."]);
  await page.getByRole("button", { name: "Delete this note" }).first().click();
  await page.getByRole("button", { name: "Yes, delete" }).click();
  await expect(latest).toHaveText(["Made-up note 1."]);

  await page.getByRole("navigation").getByRole("button", { name: "Search" }).click();
  await expect(latest).toHaveText(["Made-up note 1."]);
});

test("the remembered facts load with the Ask page, again after a new one is confirmed, and can be deleted", async ({ page }) => {
  await answerEverything(page);
  let facts: { id: number; text: string }[] = [];
  let loads = 0;
  await page.route("**/api/facts", (route) => {
    loads += 1;
    return route.fulfill({ json: { facts } });
  });
  await page.route("**/api/facts/4", (route) => {
    facts = [];
    return route.fulfill({ status: 204 });
  });
  const done = {
    type: "done", answer: "", stop_reason: "needs_confirmation", model_calls: 1, seconds: 1, citations: [],
    pending: { key: "22222222-2222-4222-8222-222222222222", tool: "rememberFact", arguments: {}, card: { title: "Remember this?", text: "I am left-handed.", action: "Remember" } },
  };
  await page.route("**/api/agent/stream", (route) => route.fulfill({ contentType: "text/event-stream", body: `data: ${JSON.stringify(done)}\n\n` }));
  await page.route("**/api/agent/confirm", (route) => {
    facts = [{ id: 4, text: "I am left-handed." }];
    return route.fulfill({ json: { message: "Remembered.", outcome: "ran" } });
  });
  await page.goto("/");
  expect(loads).toBe(0); // not before the Ask page is shown
  await page.getByRole("button", { name: "Ask your journal" }).click();
  await expect.poll(() => loads).toBeGreaterThan(0); // ready before the list is opened
  await page.getByText("What the agent remembers").click();
  await expect(page.getByText("Nothing yet.")).toBeVisible();

  await page.getByPlaceholder(/Ask about/).fill("Remember that I am left-handed");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await page.getByRole("button", { name: "Remember", exact: true }).click();
  await expect(page.locator(".fact-text")).toHaveText(["I am left-handed."]);

  await page.getByRole("button", { name: "Delete this fact" }).click();
  await page.getByRole("button", { name: "Yes, delete" }).click();
  await expect(page.getByText("Nothing yet.")).toBeVisible();
});

test("opening a quote of a deleted note says it was not found", async ({ page }) => {
  await answerEverything(page);
  const done = {
    type: "done", answer: "Your knee was sore.", stop_reason: "answered", model_calls: 1, seconds: 1, pending: null,
    citations: [{ note_id: 3, chunk_id: 1, start: 0, end: 4, quote: "knee sore" }],
  };
  await page.route("**/api/agent/stream", (route) => route.fulfill({ contentType: "text/event-stream", body: `data: ${JSON.stringify(done)}\n\n` }));
  await page.route("**/api/notes/3", (route) => route.fulfill({ status: 404, json: { error: "Note not found." } }));
  await openAsk(page);
  await page.getByPlaceholder(/Ask about/).fill("How was my knee?");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await page.getByRole("list", { name: "Quotes from your notes" }).getByRole("button").click();
  await expect(page.getByRole("alert")).toHaveText("This note was not found. It may have been deleted.");
});

test("a late answer about a deleted note does not change the form of the next one", async ({ page }) => {
  await answerEverything(page);
  await page.route("**/api/journal", (route) => route.fulfill({ json: [note(1)] }));
  let saves = 0;
  await page.route("**/api/notes", (route) => {
    saves += 1;
    return route.fulfill({ json: { note_id: saves, chunks: 1, created: true } });
  });
  let answerLate = () => {};
  const late = new Promise<void>((resolve) => (answerLate = resolve));
  await page.route("**/api/notes/1/fields", async (route) => {
    await late;
    await route.fulfill({ status: 404, json: { error: "Note not found." } });
  });
  await page.route("**/api/notes/1", (route) =>
    route.request().method() === "DELETE" ? route.fulfill({ status: 204 }) : route.fulfill({ json: note(1) }),
  );
  await page.route("**/api/notes/2", (route) => route.fulfill({ json: { ...note(2), body_part: "ankle" } }));
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByLabel("New note").fill("Made-up note 1.");
  await page.getByRole("button", { name: "Save note" }).click();
  await page.locator(".confirm-fields").getByLabel("Body part").fill("hip");
  await page.getByRole("button", { name: "Save fixes" }).click(); // its answer waits
  await page.getByRole("button", { name: "Delete this note" }).click();
  await page.getByRole("button", { name: "Yes, delete" }).click();

  await page.getByLabel("New note").fill("Made-up note 2.");
  await page.getByRole("button", { name: "Save note" }).click();
  const fields = page.locator(".confirm-fields");
  await expect(fields.getByLabel("Body part")).toHaveValue("ankle");
  await expect(fields.getByLabel("Body part")).toBeEnabled(); // not locked by the first note's fix
  const answered = page.waitForResponse("**/api/notes/1/fields");
  answerLate();
  await answered;
  await expect(fields.getByLabel("Body part")).toHaveValue("ankle");
  await expect(page.getByText("Saving the fixes failed")).toHaveCount(0);
});

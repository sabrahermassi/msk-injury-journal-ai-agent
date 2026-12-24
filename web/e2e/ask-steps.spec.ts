import { expect, test, type Page } from "@playwright/test";
import { answerToday, openAsk } from "./first-page.ts";

// The list of steps and the sources panel, with made-up events: no Python, no database, no model.
const QUOTE = "Left calf tight after the hill run.";
const NOTE = `${"Made-up line. ".repeat(20)}${QUOTE}`;
const cite = { note_id: 7, chunk_id: 1, start: NOTE.indexOf(QUOTE), end: NOTE.length, quote: QUOTE };
const tool = (name: string, status = "ran") => ({ type: "tool", tool: name, arguments: {}, result: "made up", status, seconds: 0.1 });
const model = (...tools: string[]) => ({ type: "model_call", n: 1, seconds: 0.1, tools });
const check = (...problems: string[]) => ({ type: "check", round: 1, problems });
const done = (extra: object = {}) => ({
  type: "done", answer: "Made-up answer.", stop_reason: "answered", model_calls: 1, seconds: 1, pending: null, citations: [], ...extra,
});
const pending = done({
  answer: "", stop_reason: "needs_confirmation",
  pending: { key: "22222222-2222-4222-8222-222222222222", tool: "addNote", arguments: {}, card: { title: "Save this note?", text: "Made-up note.", action: "Save" } },
});

// Each question gets the next list of events. A list with no "done" stays open, as a run still going.
async function start(page: Page, ...runs: object[][]) {
  await page.route("**/api/**", (route) => route.abort());
  await answerToday(page);
  await page.route("**/api/notes/7", (route) =>
    route.fulfill({ json: { id: 7, text: NOTE, note_date: "2024-03-11", body_part: "left calf", severity: null } }),
  );
  await page.addInitScript((queue) => {
    const real = window.fetch;
    window.fetch = (input, init) => {
      if (input !== "/api/agent/stream") return real(input, init);
      const events = (queue.shift() ?? []) as { type: string }[];
      const text = events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join("");
      const body = new ReadableStream({
        start(stream) {
          stream.enqueue(new TextEncoder().encode(text));
          if (events.some((event) => event.type === "done")) stream.close();
        },
      });
      return Promise.resolve(new Response(body));
    };
  }, runs);
  await openAsk(page);
}

async function ask(page: Page, question = "Made-up question?") {
  const box = page.getByPlaceholder("Ask about your injuries");
  await box.fill(question);
  await box.press("Enter");
}

const rows = (page: Page) => page.getByRole("list", { name: "What the agent did" }).last().getByRole("listitem");

test("the current step names the tool that is running", async ({ page }) => {
  await start(page, [model("searchNotes"), tool("searchNotes"), model("askNotes")]);
  await ask(page);
  await expect(rows(page)).toHaveText([/Searched your notes/, "Reading your notes…"]);
});

test("after a tool has finished, the agent is thinking, not running it again", async ({ page }) => {
  await start(page, [tool("searchNotes")]);
  await ask(page);
  await expect(rows(page)).toHaveText([/Searched your notes/, "Thinking…"]);
});

test("a failed step says so, and a check the agent recovered from is a retry", async ({ page }) => {
  await start(page, [tool("askDatabase", "error"), tool("searchNotes", "timed_out"), check("made up"), check(), done()]);
  await ask(page);
  await expect(rows(page)).toHaveText([
    /Looking through your journal: failed/, /Searching your notes: took too long/, /Trying again/, /Checked the answer/,
  ]);
});

test("the check that ended the run is shown as failed", async ({ page }) => {
  await start(page, [check("made up"), check("made up"), done({ stop_reason: "failed_check" })]);
  await ask(page);
  await expect(rows(page)).toHaveText([/Trying again/, /did not pass a check/]);
});

for (const [button, outcome, label, state] of [
  ["Cancel", "cancelled", "Cancelled", "done"],
  ["Cancel", "left_pending", "Cancelled, may still save", "now"],
  ["Save", "refused", "Failed", "failed"],
] as const) {
  test(`a decision that ends ${outcome} is listed as ${state}`, async ({ page }) => {
    await start(page, [pending]);
    await page.route("**/api/agent/confirm", (route) => route.fulfill({ json: { message: "Made up.", outcome } }));
    await ask(page);
    await page.getByRole("button", { name: button, exact: true }).click();
    await expect(rows(page).last()).toContainText(label);
    await expect(rows(page).last()).toHaveClass(state);
  });
}

test("while a Save is on its way the list shows the agent working", async ({ page }) => {
  await start(page, [pending]);
  let answer = () => {};
  const held = new Promise<void>((resolve) => (answer = resolve));
  await page.route("**/api/agent/confirm", async (route) => {
    await held;
    await route.fulfill({ json: { message: "Saved.", outcome: "ran" } });
  });
  await ask(page);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(rows(page).last()).toHaveClass("working");
  answer();
  await expect(rows(page).last()).toContainText("Done after your OK");
});

test("a note the page opens by itself fails quietly, and a click says why", async ({ page }) => {
  await start(page, [done({ citations: [cite] })]);
  await page.route("**/api/notes/7", (route) => route.fulfill({ status: 404, json: { error: "Note not found." } }));
  const asked = page.waitForResponse("**/api/notes/7");
  await ask(page);
  await asked;
  await expect(page.getByRole("status").first()).toHaveText("Answer ready.");
  await expect(page.getByText("This note was not found")).toHaveCount(0);
  await page.getByRole("button", { name: QUOTE }).click();
  await expect(page.getByRole("alert")).toContainText("This note was not found");
});

test("a note that fails to load does not leave the one before it open", async ({ page }) => {
  await start(page, [done({ citations: [cite, { ...cite, note_id: 8 }] })]);
  await page.route("**/api/notes/8", (route) => route.fulfill({ status: 404, json: { error: "Note not found." } }));
  await ask(page);
  await expect(page.locator(".note mark")).toHaveText(QUOTE);
  await page.getByRole("list", { name: "Quotes from your notes" }).getByRole("button").nth(1).click();
  await expect(page.getByRole("complementary", { name: "Sources" }).getByRole("alert")).toContainText("This note was not found");
  await expect(page.locator(".note")).toHaveCount(0);
});

test("a PDF source links to its page", async ({ page }) => {
  const pdf = { document_id: 3, chunk_id: 9, page: 2, section_title: "Plan", title: "Made-up report", doc_date: null, quote: QUOTE };
  await start(page, [done({ citations: [pdf] })]);
  await ask(page);
  await expect(page.getByRole("link", { name: /Made-up report · page 2 · Plan/ })).toHaveAttribute("href", "/api/documents/3/file#page=2");
});

test("picking a source far down the list brings its highlighted words into view", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 500 });
  await start(page, [done({ citations: Array.from({ length: 6 }, () => cite) })]);
  await ask(page);
  await page.getByRole("list", { name: "Quotes from your notes" }).getByRole("button").nth(5).click();
  await expect(page.locator(".note mark")).toBeInViewport();
});

test("a follow-up question is brought into view", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 500 });
  const long = done({ answer: "Made-up answer. ".repeat(60) });
  await start(page, [long], [long], [tool("searchNotes")]);
  for (const question of ["First?", "Second?", "Third?"]) await ask(page, question);
  await expect(page.getByRole("heading", { name: "You: Third?" })).toBeInViewport();
  await expect(rows(page).last()).toBeInViewport();
});

test("on a phone, Show sources moves to the sources and keeps your place", async ({ page }) => {
  const long = done({ answer: "Made-up answer. ".repeat(40), citations: [cite] });
  await start(page, [long], [long]);
  await page.setViewportSize({ width: 390, height: 700 });
  await ask(page, "First?");
  await ask(page, "Second?");
  await page.getByRole("button", { name: "Show sources" }).press("Enter");
  const panel = page.getByRole("complementary", { name: "Sources" });
  await expect(panel).toBeFocused();
  await expect(panel.locator("mark")).toBeInViewport();
  await panel.getByRole("button", { name: "Close" }).press("Enter");
  await expect(panel.getByRole("button", { name: QUOTE })).toBeFocused();
});

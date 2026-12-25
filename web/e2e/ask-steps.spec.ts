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
// What follows a "hold" is sent when the test calls window.finish().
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
      const hold = events.findIndex((event) => event.type === "hold");
      const body = new ReadableStream({
        start(stream) {
          const send = (some: { type: string }[]) => {
            stream.enqueue(new TextEncoder().encode(some.map((event) => `data: ${JSON.stringify(event)}\n\n`).join("")));
            if (some.some((event) => event.type === "done")) stream.close();
          };
          if (hold < 0) return send(events);
          send(events.slice(0, hold));
          Object.assign(window, { finish: () => send(events.slice(hold + 1)) });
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

// Sends what follows the "hold".
const finish = (page: Page) => page.evaluate(() => (window as unknown as { finish: () => void }).finish());

// The steps of the open question: a list inside a step is not a step.
const rows = (page: Page) => page.getByRole("list", { name: "What the agent did" }).locator(":scope > li");

test("the current step names the tool that is running", async ({ page }) => {
  await start(page, [model("searchNotes"), tool("searchNotes"), model("askNotes")]);
  await ask(page);
  await expect(rows(page)).toHaveText([/Chose to search your notes/, /Searched your notes/, "Reading your notes and PDFs…"]);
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
    /Wrote a database query/, /Looking through your journal: failed/, /Searching your notes: took too long/, /Trying again/, /Checked the answer/,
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

test("going back to a question opens the found note you picked there", async ({ page }) => {
  const found = { type: "found", items: [{ kind: "note", note_id: 7, note_date: "2024-03-11", body_part: "left calf" }] };
  await start(page, [found, done()], [done()]);
  await ask(page, "First?");
  await page.getByRole("button", { name: /left calf/i }).first().click();
  await expect(page.locator(".note")).toContainText(QUOTE);
  await ask(page, "Second?");
  await expect(page.locator(".note")).toHaveCount(0);
  await page.getByRole("button", { name: /First\?/ }).click();
  await expect(page.locator(".note")).toContainText(QUOTE);
});

test("a running question leaves alone the found note you went back to", async ({ page }) => {
  const found = { type: "found", items: [{ kind: "note", note_id: 7, note_date: "2024-03-11", body_part: "left calf" }] };
  await start(page, [found, done()], [{ type: "hold" }, done()]);
  await ask(page, "First?");
  await page.getByRole("button", { name: /left calf/i }).first().click();
  await ask(page, "Second?");
  await page.getByRole("button", { name: /First\?/ }).click();
  await expect(page.locator(".note")).toContainText(QUOTE);
  await finish(page);
  await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0);
  await expect(page.locator(".note")).toContainText(QUOTE);
});

test("a stopped question keeps no file it opened by itself, even after a pick elsewhere", async ({ page }) => {
  const found = { type: "found", items: [{ kind: "note", note_id: 7, note_date: "2024-03-11", body_part: "left calf" }] };
  await start(page, [found, done()], [found]);
  await ask(page, "First?");
  await page.getByRole("button", { name: /left calf/i }).first().click();
  await ask(page, "Second?");
  await expect(page.locator(".note")).toContainText(QUOTE);
  await page.getByRole("button", { name: /First\?/ }).click();
  await page.getByRole("button", { name: /left calf/i }).first().click();
  await page.getByRole("button", { name: "Stop" }).click();
  const second = page.getByRole("button", { name: /Second\?/ });
  await second.click();
  await expect(second).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("complementary", { name: "Sources" })).toHaveCount(0);
});

test("an answer you went back to wait for opens its quote, after a pick elsewhere", async ({ page }) => {
  const found = { type: "found", items: [{ kind: "note", note_id: 7, note_date: "2024-03-11", body_part: "left calf" }] };
  await start(page, [found, done()], [{ type: "hold" }, done({ citations: [cite] })]);
  await ask(page, "First?");
  await page.getByRole("button", { name: /left calf/i }).first().click();
  await ask(page, "Second?");
  await page.getByRole("button", { name: /First\?/ }).click();
  await page.getByRole("button", { name: /left calf/i }).first().click();
  await page.getByRole("button", { name: /Second\?/ }).click();
  await finish(page);
  await expect(page.locator(".note mark")).toHaveText(QUOTE);
});

for (const [ending, last] of [["stopped", null], ["finished", done({ citations: [cite] })]] as const) {
  test(`each question keeps its own pick: the running one ${ending}`, async ({ page }) => {
    const found = { type: "found", items: [{ kind: "note", note_id: 7, note_date: "2024-03-11", body_part: "left calf" }] };
    await start(page, [done({ citations: [cite] })], last ? [found, { type: "hold" }, last] : [found]);
    await ask(page, "First?");
    await ask(page, "Second?");
    await page.getByRole("button", { name: /left calf/i }).first().click();
    await page.getByRole("button", { name: /First\?/ }).click();
    if (last) await page.getByRole("button", { name: /Second\?/ }).click();
    if (last) await finish(page);
    else await page.getByRole("button", { name: "Stop", exact: true }).click();
    await expect(page.getByRole("button", { name: "Stop", exact: true })).toHaveCount(0);
    if (!last) await page.getByRole("button", { name: /Second\?/ }).click();
    await expect(page.locator(".note")).toContainText(QUOTE);
    await expect(page.locator(".note mark")).toHaveCount(0);
  });
}

test("a PDF source shows its quote and links to its page", async ({ page }) => {
  const pdf = { document_id: 3, chunk_id: 9, page: 2, section_title: "Plan", title: "Made-up report", doc_date: null, quote: QUOTE };
  await start(page, [done({ citations: [pdf] })]);
  await ask(page);
  const reading = page.getByRole("complementary", { name: "Sources" });
  await expect(reading).toContainText("Made-up reportPDF · page 2 · Plan");
  await expect(reading.locator("mark")).toHaveText(QUOTE);
  await expect(reading.getByRole("link", { name: "Open PDF" })).toHaveAttribute("href", "/api/documents/3/file#page=2");
});

test("the X closes the source, and only a press on a source opens it again", async ({ page }) => {
  await start(page, [done({ citations: [cite] })], [done()]);
  await ask(page, "First?");
  const reading = page.getByRole("complementary", { name: "Sources" });
  await reading.getByRole("button", { name: "Close the source" }).click();
  await expect(reading).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Agent history" })).toBeFocused();
  await ask(page, "Second?");
  await page.getByRole("region", { name: "Agent history" }).getByRole("button", { name: /First\?/ }).click();
  await expect(rows(page).first()).toBeVisible();
  await expect(reading).toHaveCount(0);
  await page.getByRole("list", { name: "Quotes from your notes" }).getByRole("button").click();
  await expect(reading.locator("mark")).toHaveText(QUOTE);
});

test("on a phone, a PDF source opened again after the X is brought into view", async ({ page }) => {
  const pdf = { document_id: 3, chunk_id: 9, page: 2, section_title: "Plan", title: "Made-up report", doc_date: null, quote: QUOTE };
  await start(page, [done({ citations: [pdf] })]);
  await page.setViewportSize({ width: 390, height: 500 });
  await ask(page);
  const reading = page.getByRole("complementary", { name: "Sources" });
  await reading.getByRole("button", { name: "Close the source" }).click();
  await page.getByRole("list", { name: "Quotes from your notes" }).getByRole("button").click();
  await expect(reading.locator("mark")).toBeInViewport();
});

test("picking a source far down the list brings its highlighted words into view", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 500 });
  await start(page, [done({ citations: Array.from({ length: 6 }, () => cite) })]);
  await ask(page);
  await page.getByRole("list", { name: "Quotes from your notes" }).getByRole("button").nth(5).click();
  await expect(page.locator(".note mark")).toBeInViewport();
});

test("many questions never make the page itself scroll", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 600 });
  const long = [done({ answer: "Made-up answer. ".repeat(60) })];
  await start(page, long, long, long, long);
  for (const question of ["First?", "Second?", "Third?", "Fourth?"]) await ask(page, question);
  await expect(page.getByRole("heading", { name: "You: Fourth?" })).toBeInViewport();
  const extra = () => page.evaluate(() => document.documentElement.scrollHeight - window.innerHeight);
  await expect.poll(extra).toBe(0);
});

test("a follow-up question is brought into view", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 500 });
  const long = done({ answer: "Made-up answer. ".repeat(60) });
  await start(page, [long], [long], [tool("searchNotes")]);
  for (const question of ["First?", "Second?", "Third?"]) await ask(page, question);
  await expect(page.getByRole("heading", { name: "You: Third?" })).toBeInViewport();
  await expect(rows(page).last()).toBeInViewport();
});

const longText = { type: "text", text: "Made-up line. ".repeat(200) };
const scrolled = (page: Page) => page.evaluate(() => new Promise((ready) => requestAnimationFrame(() => requestAnimationFrame(ready))));

for (const [where, width] of [["beside the history", 1440], ["on a phone", 390]] as const) {
  test(`${where}, the chat follows the answer as it is written`, async ({ page }) => {
    await start(page, [longText, { type: "hold" }, { type: "text", text: "The last words." }]);
    await page.setViewportSize({ width, height: 600 });
    await ask(page);
    await expect(page.getByText("Writing… not checked yet")).toBeInViewport();
    await finish(page);
    await expect(page.locator(".draft")).toContainText("The last words.");
    await expect(page.getByText("Writing… not checked yet")).toBeInViewport();
  });

  test(`${where}, scrolling back stops the chat following`, async ({ page }) => {
    await start(page, [longText, { type: "hold" }, done({ answer: "Made-up answer. ".repeat(200) })]);
    await page.setViewportSize({ width, height: 600 });
    await ask(page);
    await expect(page.getByText("Writing… not checked yet")).toBeInViewport();
    await page.getByRole("heading", { name: "You: Made-up question?" }).evaluate((heading) => heading.scrollIntoView());
    await scrolled(page);
    await finish(page);
    await expect(page.getByRole("status").first()).toHaveText("Answer ready.");
    await expect(page.getByRole("heading", { name: "You: Made-up question?" })).toBeInViewport();
  });
}

test("on a phone, text added while the end is still on screen does not move the page", async ({ page }) => {
  await start(page, [longText, { type: "hold" }, { type: "text", text: "The last words." }]);
  await page.setViewportSize({ width: 390, height: 600 });
  await ask(page);
  await expect(page.getByText("Writing… not checked yet")).toBeInViewport();
  await page.evaluate(() => window.scrollBy(0, 150));
  await scrolled(page);
  const at = () => page.evaluate(() => window.scrollY);
  const before = await at();
  await finish(page);
  await expect(page.locator(".draft")).toContainText("The last words.");
  expect(await at()).toBe(before);
});

test("a medical warning stays on screen while a long answer is written", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 600 });
  await start(page, [{ type: "emergency", level: "emergency", message: "Made-up warning." }, longText]);
  await ask(page);
  await expect(page.getByText("Made-up line.")).toHaveCount(1);
  await expect(page.getByRole("alert")).toBeInViewport();
});

test("on a phone, an earlier question of the history opens its steps and its note again", async ({ page }) => {
  const long = done({ answer: "Made-up answer. ".repeat(40), citations: [cite] });
  await start(page, [long], [long]);
  await page.setViewportSize({ width: 390, height: 700 });
  await ask(page, "First?");
  await ask(page, "Second?");
  const history = page.getByRole("region", { name: "Agent history" });
  const first = history.getByRole("button", { name: /First\?/ });
  await expect(first).toHaveAttribute("aria-expanded", "false");
  await first.press("Enter");
  await expect(first).toHaveAttribute("aria-expanded", "true");
  await expect(first).toBeFocused();
  await expect(page.locator(".note mark")).toHaveText(QUOTE);
  await first.press("Enter");
  await expect(first).toHaveAttribute("aria-expanded", "false");
  await expect(rows(page)).toHaveCount(0);
});

const found = {
  type: "found",
  items: [
    { kind: "note", note_id: 7, date: "2024-03-11", body_part: "left calf" },
    { kind: "note", note_id: 8, date: "2024-03-01", body_part: "left calf" },
    { kind: "pdf", document_id: 9, page: 3, title: "Knee MRI", date: null },
  ],
};

test("every step and file stays shown, while the agent works and after", async ({ page }) => {
  const finished = done({ citations: [cite] });
  await start(page, [model("askNotes"), found], [model("askNotes"), found, tool("askNotes"), check(), finished]);
  await ask(page);
  const history = page.getByRole("region", { name: "Agent history" });
  await expect(history.getByRole("list", { name: "Found" }).getByRole("listitem")).toHaveCount(3);
  await expect(page.locator(".result-line")).toHaveCount(0);

  await page.getByRole("button", { name: "Stop" }).click();
  await ask(page);
  await expect(rows(page)).toHaveText([
    /Chose to read your notes/, /Searched your journal/, /Found 2 notes and 1 PDF page/,
    /Read them together and wrote the answer/, /Used 1 of 3/, /Checked the answer/,
  ]);
  await expect(history.getByRole("list", { name: "Quotes from your notes" }).getByRole("button")).toHaveAttribute("aria-current", "true");
  await expect(history.getByRole("list", { name: "Read, not used" }).getByRole("listitem")).toHaveCount(2);
  await expect(page.locator(".result-line")).toHaveText(/Passed the checks Quoted from 1 note · 1\.0 s/);

  await history.getByRole("button", { name: /Knee MRI/ }).click();
  const reading = page.getByRole("complementary", { name: "Sources" });
  await expect(reading.getByRole("link", { name: "Open PDF" })).toHaveAttribute("href", "/api/documents/9/file#page=3");
});

test("a database query and its rows are steps, before and after your OK", async ({ page }) => {
  const sql = "SELECT note_date FROM journal LIMIT 1";
  const pending = { key: "22222222-2222-4222-8222-222222222222", tool: "askDatabase", arguments: { sql }, card: { title: "Look up your notes?", text: sql, action: "Run" } };
  await start(page, [done({ stop_reason: "needs_confirmation", pending })]);
  await page.route("**/api/agent/confirm", (route) =>
    route.fulfill({ json: { message: "Note date: 2026-04-02", outcome: "ran", details: `SQL: ${sql}\n1 row:\nnote_date\n2026-04-02` } }),
  );
  await ask(page);
  const history = page.getByRole("region", { name: "Agent history" });
  await expect(history).toContainText(sql);
  await page.getByRole("button", { name: "Run" }).click();
  await expect(rows(page)).toHaveText([
    /Wrote a database query/, /Done after your OK/, /Ran it: 1 row/, /Answered/,
  ]);
  await expect(history.getByRole("cell", { name: "2026-04-02" })).toBeVisible();
  await expect(page.locator(".confirm-card")).not.toContainText("SELECT");
});

test("an answer with no passed check has no result line", async ({ page }) => {
  await start(page, [tool("askNotes"), done({ citations: [cite] })]);
  await ask(page);
  await expect(page.getByText("Made-up answer.")).toBeVisible();
  await expect(page.locator(".result-line")).toHaveCount(0);
});

test("on a phone, the steps come before what is being read", async ({ page }) => {
  await start(page, [model("askNotes"), found]);
  await page.setViewportSize({ width: 390, height: 800 });
  await ask(page);
  const steps = page.getByRole("region", { name: "Agent history" });
  await expect(steps).toContainText("Found 2 notes and 1 PDF page");
  const top = async (of: typeof steps) => (await of.boundingBox())!.y;
  expect(await top(page.getByRole("complementary", { name: "Sources" }))).toBeGreaterThan(await top(steps));
});

test("two searches each list what they found", async ({ page }) => {
  const note = (id: number) => ({ type: "found", items: [{ kind: "note", note_id: id, date: null, body_part: `part ${id}` }] });
  await start(page, [note(7), tool("searchNotes"), note(8)]);
  await ask(page);
  const lists = page.getByRole("list", { name: "Found" });
  await expect(lists.first()).toHaveText("Part 7Note");
  await expect(lists.last()).toHaveText("Part 8Note");
});

test("a crisis message takes the whole width", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 800 });
  await start(page, [done({ answer: "", emergency: { level: "crisis", message: "Made-up crisis message." } })]);
  await ask(page);
  await expect(page.getByRole("region", { name: "Agent history" })).toHaveCount(0);
  const width = async (selector: string) => (await page.locator(selector).boundingBox())!.width;
  expect(await width(".desk .chat")).toBe(await width(".desk"));
});

test("under a medical warning, a hidden answer has no result line either", async ({ page }) => {
  const answer = "I could not find that in your notes.";
  const citations = [cite];
  await start(page, [
    { type: "check", round: 1, problems: [] },
    done({ answer, citations, emergency: { level: "medical", message: "Made-up warning." } }),
  ]);
  await ask(page, "Made-up question");
  await expect(page.getByText("Made-up warning.")).toBeVisible();
  await expect(page.locator(".result-line")).toHaveCount(0);
});

test("under a medical warning, a search that found nothing shows only the warning", async ({ page }) => {
  const answer = "I could not find that in your notes.";
  await start(page, [done({ answer, emergency: { level: "medical", message: "Made-up warning." } })]);
  await ask(page);
  await expect(page.getByRole("alert")).toContainText("Made-up warning.");
  await expect(page.getByText(answer)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Search your journal for this" })).toHaveCount(0);
});

test("a file shown during a run does not stay once it ends, after you looked at another question", async ({ page }) => {
  const file = { type: "found", items: [{ kind: "pdf", document_id: 9, page: 3, title: "Knee MRI", date: null }] };
  await start(page, [done({ citations: [cite] })], [file, { type: "hold" }, done()]);
  await ask(page, "First?");
  await ask(page, "Second?");
  const history = page.getByRole("region", { name: "Agent history" });
  await history.getByRole("button", { name: /First\?/ }).click();
  await finish(page);
  await expect(page.getByRole("status").first()).toHaveText("Answer ready.");
  await history.getByRole("button", { name: /Second\?/ }).click();
  await expect(page.getByRole("complementary", { name: "Sources" })).toHaveCount(0);
});

test("a cancelled query does not say it returned something", async ({ page }) => {
  const query = { key: "22222222-2222-4222-8222-222222222222", tool: "askDatabase", arguments: { sql: "SELECT 1" }, card: { title: "Look up your notes?", text: "SELECT 1", action: "Run" } };
  await start(page, [done({ stop_reason: "needs_confirmation", pending: query })]);
  await page.route("**/api/agent/confirm", (route) => route.fulfill({ json: { message: "Not run.", outcome: "cancelled" } }));
  await ask(page);
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(rows(page).last()).toContainText("Cancelled");
  await expect(page.locator(".confirm-card")).not.toContainText("what it returned");
});

test("a cell that says No rows is still a row", async ({ page }) => {
  const result = "SQL: SELECT text FROM journal\n1 row:\ntext\nNo rows.";
  await start(page, [{ ...tool("askDatabase"), result }, done()]);
  await ask(page);
  await expect(rows(page).filter({ hasText: "Ran it: 1 row" })).toBeVisible();
});

test("Stop takes away the note the agent opened by itself", async ({ page }) => {
  const one = { type: "found", items: [{ kind: "note", note_id: 7, note_date: "2024-03-11", body_part: "left calf" }] };
  await start(page, [one]);
  await ask(page);
  await expect(page.locator(".note")).toBeVisible();
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.locator(".note")).toHaveCount(0);
});

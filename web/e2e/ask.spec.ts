import { expect, test } from "@playwright/test";
import { answerToday, openAsk } from "./first-page.ts";

// The API is answered here with made-up data: no Python, no database, no model.
const QUOTE = "Left calf tight after the hill run.";
const NOTE = `March 11, 2024. ${QUOTE} Foam rolled it for ten minutes.`;
const ANSWER = "Your left calf was tight after a hill run.";

const events = [
  { type: "tool", tool: "askNotes", arguments: { question: "calf" }, result: "made up", status: "ran", seconds: 0.1 },
  { type: "text", text: ANSWER },
  {
    type: "done",
    answer: ANSWER,
    stop_reason: "answered",
    model_calls: 1,
    seconds: 0.2,
    pending: null,
    citations: [{ note_id: 7, chunk_id: 1, start: NOTE.indexOf(QUOTE), end: NOTE.indexOf(QUOTE) + QUOTE.length, quote: QUOTE }],
  },
];

test("a question gets an answer with its source, and the source opens the note", async ({ page }) => {
  const unexpected: string[] = [];
  const asked: string[] = [];
  await page.route("**/api/**", (route) => {
    unexpected.push(route.request().url());
    return route.abort();
  });
  await answerToday(page);
  await page.route("**/api/agent/stream", (route) => {
    asked.push(route.request().postDataJSON().question);
    const body = events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join("");
    return route.fulfill({ contentType: "text/event-stream", body });
  });
  await page.route("**/api/notes/7", (route) =>
    route.fulfill({ json: { id: 7, text: NOTE, note_date: "2024-03-11", body_part: "left calf", severity: null } }),
  );

  await openAsk(page);
  await page.getByPlaceholder("Ask about your injuries").fill("How was my calf?");
  await page.getByRole("button", { name: "Ask", exact: true }).click();

  await expect(page.locator(".answer").getByText(ANSWER)).toBeVisible();
  await expect(page.getByRole("list", { name: "What the agent did" })).toContainText("Read your notes and PDFs");
  const sources = page.getByRole("list", { name: "Quotes from your notes" });
  await expect(sources.getByRole("listitem")).toHaveCount(1);
  await expect(page.locator(".note mark")).toHaveText(QUOTE); // the first source's note is already open
  await sources.getByRole("button", { name: QUOTE }).click();
  await expect(page.locator(".note mark")).toHaveText(QUOTE);
  await expect(page.getByPlaceholder("Ask about your injuries")).toHaveValue("");

  expect(asked).toEqual(["How was my calf?"]);
  expect(unexpected).toEqual([]);
});

test("each source opens its note, and an earlier answer's sources can be shown again", async ({ page }) => {
  await answerToday(page);
  const second = "Foam rolled it for ten minutes.";
  const done = events[2];
  const citations = [
    ...done.citations!,
    { note_id: 7, chunk_id: 1, start: NOTE.indexOf(second), end: NOTE.indexOf(second) + second.length, quote: second },
  ];
  let asked = 0;
  await page.route("**/api/agent/stream", (route) => {
    asked += 1;
    const answer = asked === 1 ? { ...done, citations } : { ...done, citations: [] };
    return route.fulfill({ contentType: "text/event-stream", body: `data: ${JSON.stringify(answer)}\n\n` });
  });
  await page.route("**/api/notes/7", (route) =>
    route.fulfill({ json: { id: 7, text: NOTE, note_date: "2024-03-11", body_part: "left calf", severity: null } }),
  );

  await openAsk(page);
  const box = page.getByPlaceholder("Ask about your injuries");
  const ask = page.getByRole("button", { name: "Ask", exact: true });
  await box.fill("How was my calf?");
  await ask.click();

  const sources = page.getByRole("list", { name: "Quotes from your notes" });
  await expect(sources.getByRole("listitem")).toHaveCount(2);
  await sources.getByRole("button", { name: second }).click();
  await expect(page.locator(".note mark")).toHaveText(second);

  await box.fill("And my knee?");
  await ask.click();
  await expect(page.getByRole("complementary", { name: "Sources" })).toHaveCount(0); // nothing to read: no empty column
  await page.getByRole("button", { name: /How was my calf\?/ }).click();
  await expect(sources.getByRole("listitem")).toHaveCount(2);
  await expect(page.locator(".note mark")).toHaveText(second);
});

test("the heartbeat shows while the agent works, not while it waits for your OK", async ({ page }) => {
  await answerToday(page);
  let answer = () => {};
  const held = new Promise<void>((resolve) => (answer = resolve));
  const done = {
    ...events[2], answer: "", stop_reason: "needs_confirmation", citations: [],
    pending: { key: "22222222-2222-4222-8222-222222222222", tool: "addNote", arguments: {}, card: { title: "Save this note?", text: "Made-up note.", action: "Save" } },
  };
  await page.route("**/api/agent/stream", async (route) => {
    await held;
    await route.fulfill({ contentType: "text/event-stream", body: `data: ${JSON.stringify(done)}\n\n` });
  });

  await openAsk(page);
  await page.getByPlaceholder("Ask about your injuries").fill("Save a note: made-up note.");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const heartbeat = page.locator(".run li.working svg");
  await expect(heartbeat).toBeVisible();

  answer();
  await expect(page.getByText("Waiting for your OK")).toBeVisible();
  await expect(heartbeat).toHaveCount(0);
});

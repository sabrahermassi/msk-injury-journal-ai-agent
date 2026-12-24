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
  // The hidden Documents page loads its list when the app opens.
  await page.route("**/api/documents", (route) => route.fulfill({ json: { documents: [] } }));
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
  const sources = page.getByRole("list", { name: "Quotes from your notes" });
  await expect(sources.getByRole("listitem")).toHaveCount(1);
  await sources.getByRole("button", { name: QUOTE }).click();
  await expect(page.locator("mark")).toHaveText(QUOTE); // the note opens with the quoted words marked

  expect(asked).toEqual(["How was my calf?"]);
  expect(unexpected).toEqual([]);
});

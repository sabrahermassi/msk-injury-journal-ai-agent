import { expect, test, type Page } from "@playwright/test";
import { answerToday, openAsk } from "./first-page.ts";

// The API is answered here with made-up data: no Python, no database, no model.
const MESSAGE = "This may still have been saved. Check your journal before you try again.";
const done = {
  type: "done",
  answer: "",
  stop_reason: "needs_confirmation",
  model_calls: 1,
  seconds: 0.2,
  citations: [],
  pending: {
    key: "22222222-2222-4222-8222-222222222222",
    tool: "addNote",
    arguments: { text: "Left calf tight." },
    card: { title: "Save this note?", text: "Left calf tight.", action: "Save" },
  },
};

async function askToSave(page: Page, message: string, pending: object = done.pending) {
  await page.route("**/api/**", (route) => route.abort());
  await answerToday(page);
  await page.route("**/api/documents", (route) => route.fulfill({ json: { documents: [] } }));
  await page.route("**/api/agent/stream", (route) =>
    route.fulfill({ contentType: "text/event-stream", body: `data: ${JSON.stringify({ ...done, pending })}\n\n` }),
  );
  await page.route("**/api/agent/confirm", (route) => route.fulfill({ status: 504, json: { error: message } }));

  await openAsk(page);
  await page.getByPlaceholder("Ask about your injuries").fill("Add a note: left calf tight.");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
}

test("a Confirm that ran out of time is not shown as failed", async ({ page }) => {
  await askToSave(page, MESSAGE);
  await expect(page.locator(".confirm-card .state")).toHaveText("Needs your OK");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.locator(".confirm-card .state")).toHaveText("Not sure");

  await expect(page.getByRole("status").filter({ hasText: MESSAGE })).toHaveText(`Not sure: ${MESSAGE}`);
  await expect(page.locator(".confirm-card")).not.toHaveClass(/tone-failed/);
  await expect(page.getByRole("button", { name: "Save", exact: true })).toBeEnabled(); // the user can still try again
  await expect(page.getByRole("button", { name: "Cancel", exact: true })).toHaveCount(0); // it could not promise "Not saved"
  await page.locator(".confirm-card").screenshot({ path: test.info().outputPath("card.png") });
});

test("a Cancel that ran out of time can be pressed again", async ({ page }) => {
  await askToSave(page, "This took too long. Try again.");
  await page.getByRole("button", { name: "Cancel", exact: true }).click();

  await expect(page.locator(".decision")).toHaveText("Failed: This took too long. Try again.");
  await expect(page.getByRole("button", { name: "Cancel", exact: true })).toBeEnabled();
});

test("a retry that fails does not turn Not sure into Failed", async ({ page }) => {
  await askToSave(page, MESSAGE);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.locator(".decision")).toHaveText(`Not sure: ${MESSAGE}`);

  // The first Confirm finished late, so Python forgot the key.
  await page.route("**/api/agent/confirm", (route) =>
    route.fulfill({ status: 404, json: { error: "This card has expired or was already handled. Ask again." } }),
  );
  const answered = page.waitForResponse((response) => response.url().endsWith("/api/agent/confirm") && response.status() === 404);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await answered;

  await expect(page.locator(".decision")).toHaveText(`Not sure: ${MESSAGE}`);
  await expect(page.getByRole("button", { name: "Cancel", exact: true })).toHaveCount(0);
});

test("a fact that ran out of time does not send the user to the journal", async ({ page }) => {
  const card = { title: "Remember this for future chats?", text: "I am left-handed.", action: "Remember" };
  await askToSave(page, MESSAGE, { ...done.pending, tool: "rememberFact", arguments: { fact: card.text }, card });
  await page.getByRole("button", { name: "Remember", exact: true }).click();

  await expect(page.locator(".decision")).toHaveText(
    "Not sure: This may still have been saved. If you are not sure, ask again: the same fact is not saved twice.",
  );
  await expect(page.getByRole("button", { name: "Cancel", exact: true })).toHaveCount(0);
  await page.locator(".confirm-card").screenshot({ path: test.info().outputPath("fact.png") });
});

test("a query that ran out of time failed: it saves nothing", async ({ page }) => {
  const card = { title: "Look this up in your notes?", text: "SELECT count(*) FROM notes", action: "Look it up" };
  await askToSave(page, MESSAGE, { ...done.pending, tool: "askDatabase", arguments: { sql: card.text }, card });
  await page.getByRole("button", { name: "Look it up", exact: true }).click();

  await expect(page.locator(".decision")).toHaveText("Failed: The query took too long. It saves nothing, so you can ask again.");
  await page.locator(".confirm-card").screenshot({ path: test.info().outputPath("query.png") });
});

test("a lost connection on Save says so in plain words", async ({ page }) => {
  await askToSave(page, MESSAGE);
  await page.route("**/api/agent/confirm", (route) => route.abort());
  await page.getByRole("button", { name: "Save", exact: true }).click();

  await expect(page.locator(".decision")).toHaveText("Not sure: The connection was lost, so it may have saved. Try again: it is never saved twice.");
  await expect(page.getByRole("button", { name: "Save", exact: true })).toBeEnabled();
});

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
  await page.getByRole("button", { name: "Edit details" }).click();
  await page.getByRole("slider", { name: "Pain level", exact: true }).fill("6");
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
  await page.getByRole("slider", { name: "Pain level", exact: true }).fill("6");
  await expect(page.getByRole("button", { name: "Looks right" })).toHaveClass("secondary");
  await expect(page.getByRole("button", { name: "Save fixes" })).toBeEnabled();
});

test("Search lists the latest notes before any search, and again after an empty one", async ({ page }) => {
  await fakes(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Search your journal" }).click();
  const latest = page.getByRole("heading", { name: "Latest entries" });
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
  await page.getByRole("button", { name: "Edit details" }).click();
  await page.getByRole("slider", { name: "Pain level", exact: true }).fill("6");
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
  const edit = page.getByRole("button", { name: "Edit details" });
  await edit.click();
  await page.getByRole("slider", { name: "Pain level", exact: true }).fill("6");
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
  await page.getByRole("button", { name: "Edit details" }).click();
  await page.getByRole("slider", { name: "Pain level", exact: true }).fill("6");
  await page.getByRole("button", { name: "Save fixes" }).click();
  await expect(page.getByText("Made-up outage.")).toBeVisible();
  await expect(page.getByRole("slider", { name: "Pain level", exact: true })).toHaveValue("6");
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
  await page.getByRole("button", { name: "Edit details" }).click();
  const inList = page.locator(".results .confirm");
  await inList.getByRole("slider", { name: "Pain level", exact: true }).fill("6");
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
  await expect(page.getByRole("heading", { name: "Latest entries" })).toBeVisible();
  await expect(page.getByRole("searchbox").filter({ visible: true })).toHaveValue("");
});

test("Search with nothing saved says so", async ({ page }) => {
  await fakes(page, []);
  await openSearch(page);
  await expect(page.getByText("No entries yet. Add one with New entry.")).toBeVisible();
});

test("on a phone, the closed menu takes no focus, and Escape closes the open one", async ({ page }) => {
  await fakes(page);
  await page.setViewportSize({ width: 390, height: 800 });
  await page.goto("/");
  const menu = page.getByRole("button", { name: "Menu" });
  await menu.focus();
  await page.keyboard.press("Tab");
  await expect(page.locator(".sidebar :focus")).toHaveCount(0);
  await menu.click();
  await expect(page.getByRole("button", { name: "Doctor summary" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "Doctor summary" })).toBeHidden();
  await expect(menu).toBeFocused();
});

test("a note shows its edit fields or the delete question, never both", async ({ page }) => {
  await fakes(page);
  await openSearch(page);
  const edit = page.getByRole("button", { name: "Edit details" });
  const remove = page.getByRole("button", { name: "Delete this note" });
  const fields = page.locator(".results .confirm");
  const question = page.getByRole("group", { name: "Delete this note?" });
  const placeOf = async () => [(await edit.boundingBox())!.x, (await remove.boundingBox())!.x];
  const place = await placeOf();
  await edit.click();
  await expect(fields).toBeVisible();
  await remove.click();
  expect(await placeOf()).toEqual(place); // the buttons do not move when the question opens
  await expect(question).toBeVisible();
  await expect(fields).toHaveCount(0);
  await question.getByRole("button", { name: "Cancel" }).click();
  await expect(question).toHaveCount(0);
  await expect(fields).toHaveCount(0);
  await expect(remove).toBeFocused();
  await remove.click();
  await edit.click();
  await expect(fields).toBeVisible();
  await expect(question).toHaveCount(0);
  await expect(remove).not.toBeFocused();
});

test("while a note is being deleted its buttons wait, and a failed delete says so", async ({ page }) => {
  await fakes(page);
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/api/notes/7", async (route) => {
    if (route.request().method() !== "DELETE") return route.fulfill({ json: NOTE });
    await held;
    return route.fulfill({ status: 503, json: { error: "Made-up outage." } });
  });
  await openSearch(page);
  await page.getByRole("button", { name: "Delete this note" }).click();
  await page.getByRole("button", { name: "Yes, delete" }).click();
  await expect(page.getByRole("button", { name: "Edit details" })).toBeDisabled();
  release();
  await expect(page.getByText("Made-up outage.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Edit details" })).toBeEnabled();
});

test("a pain level is coloured by its group, and no level gets no colour", async ({ page }) => {
  await fakes(page, [2, 5, 8, null].map((severity, i) => ({ ...NOTE, id: i + 1, severity })));
  await openSearch(page);
  const pills = page.locator(".results .pill:visible");
  await expect(pills).toHaveClass(["pill pain-low", "pill pain-mid", "pill pain-high", "pill"]);
  await expect(pills).toHaveText(["2 / 10", "5 / 10", "8 / 10", "No pain level"]);
});

test("a very long word does not push a page sideways", async ({ page }) => {
  const word = "Madeupword".repeat(10);
  await page.route("**/api/**", (route) => route.abort());
  await answerToday(page);
  await page.route("**/api/journal", (route) => route.fulfill({ json: [{ id: 1, text: word, body_part: word, severity: 4, note_date: "2026-12-20", score: null }] }));
  await page.route("**/api/journal/timeline", (route) => route.fulfill({ json: [{ note_id: 1, note_date: "2026-12-20", severity: 4, body_part: word }] }));
  await page.route("**/api/documents", (route) => route.fulfill({ json: { documents: [] } }));
  const extra = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  await page.goto("/");
  await expect(page.locator(".results:visible")).toBeVisible();
  expect(await extra()).toBe(0);
  await page.setViewportSize({ width: 320, height: 700 });
  expect(await extra()).toBe(0);
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.getByRole("button", { name: "Search your journal" }).click();
  await expect(page.locator(".results:visible")).toBeVisible();
  expect(await extra()).toBe(0);
});

test("a lost connection shows the page's own words on the summary", async ({ page }) => {
  await page.route("**/api/**", (route) => route.abort());
  await answerToday(page);
  await page.route(/\/api\/journal\/summary(\?|$)/, (route) => route.abort());
  await page.goto("/");
  await page.getByRole("button", { name: "Doctor summary" }).click();
  await expect(page.getByText("Loading the summary failed. Try again in a moment.")).toBeVisible();
});

test("on a phone, a short page does not stretch the top bar", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await fakes(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Menu" }).click();
  await page.getByRole("button", { name: "Ask your journal" }).click();
  await expect(page.getByPlaceholder("Ask about your injuries")).toBeVisible();
  expect((await page.locator(".topbar").boundingBox())!.height).toBeLessThan(70);
});

test("an empty journal offers no View all", async ({ page }) => {
  await fakes(page, []);
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Write your first note" })).toBeVisible();
  await expect(page.getByRole("button", { name: "View all" })).toHaveCount(0);
});

test("on New entry the two views are a switch, so only the task's own button is solid green", async ({ page }) => {
  await fakes(page);
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  const background = (name: string) => page.getByRole("button", { name, exact: true }).evaluate((b) => getComputedStyle(b).backgroundColor);
  await page.getByRole("button", { name: "Upload a PDF" }).click();
  await page.mouse.move(0, 0);
  const main = await page.locator(".file-pick-button").evaluate((b) => getComputedStyle(b).backgroundColor);
  await expect.poll(() => background("Upload a PDF")).not.toBe(main);
});

test("on a phone, buttons are at least 44px high", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await fakes(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Menu" }).click();
  await page.getByRole("button", { name: "New entry" }).click();
  const short = () =>
    page.locator("main button:visible, .file-pick-button:visible").evaluateAll((all) => all.filter((b) => (b as HTMLElement).offsetHeight < 44).map((b) => b.textContent));
  await expect(page.getByRole("button", { name: "Save note" })).toBeVisible();
  expect(await short()).toEqual([]);
  await page.getByRole("button", { name: "Upload a PDF" }).click();
  expect(await short()).toEqual([]);
});

test("the switch's colour stretches across to the chosen side", async ({ page }) => {
  await fakes(page);
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  const width = () => page.locator(".entry-kinds").evaluate((box) => parseFloat(getComputedStyle(box, "::before").width));
  const rest = await width();
  const chosen = page.getByRole("button", { name: "Upload a PDF" });
  await chosen.click();
  await expect.poll(width, { intervals: [30] }).toBeGreaterThan(rest * 1.2); // in between it is longer than one side
  // the chosen label is bold, so with some fonts the switch widens: the side it rests on is the measure, not the old one
  await expect.poll(async () => Math.abs((await width()) - (await chosen.boundingBox())!.width)).toBeLessThan(1);
});

test("search sends the pain level and date range chosen, and Clear resets them", async ({ page }) => {
  await page.clock.setFixedTime(new Date("2026-12-25T12:00:00"));
  await fakes(page);
  const asked: unknown[] = [];
  await page.route("**/api/journal", (route) => {
    asked.push(route.request().postDataJSON());
    return route.fulfill({ json: [NOTE] });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "Search your journal" }).click();
  await expect(page.getByRole("button", { name: "Clear" })).toHaveCount(0);
  const pain = page.getByRole("slider", { name: "Lowest pain level" });
  await pain.fill("4");
  await expect(page.locator(".pain-filter")).toContainText("4 or more");
  await page.getByRole("combobox", { name: "Date" }).selectOption("30");
  await page.locator(".search").getByRole("button", { name: "Search" }).click();
  await expect.poll(() => asked.at(-1)).toEqual({ filters: { min_severity: 4, date_from: "2026-11-25", date_to: "2026-12-25" } });
  await page.getByRole("button", { name: "Clear" }).click();
  await expect(pain).toHaveValue("0");
  await expect(page.getByRole("combobox", { name: "Date" })).toHaveValue("");
});

test("the Doctor summary preview keeps its full width", async ({ page }) => {
  await fakes(page);
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/");
  await page.getByRole("button", { name: "Doctor summary" }).click();
  const outline = await page.locator(".sum-outline").boundingBox();
  expect(outline?.width).toBe(640);
});

test("an answer that was not found offers a search for the same words", async ({ page }) => {
  await fakes(page);
  await answer(page, done({ answer: "I could not find that in your notes." }));
  await ask(page);
  await page.getByRole("button", { name: "Search your journal for this" }).click();
  await expect(page.getByRole("searchbox").filter({ visible: true })).toHaveValue("when did I last hurt my back");
});

test("a running answer can be stopped, and asking again works", async ({ page }) => {
  await fakes(page);
  await page.route("**/api/agent/stream", () => {}); // never answers
  await ask(page);
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByRole("alert")).toContainText("Stopped.");
  await expect(page.getByRole("button", { name: "Try again" })).toBeEnabled();
  await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeVisible();
});

test("an empty search hands its words to the agent without sending them", async ({ page }) => {
  await fakes(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Search your journal" }).click();
  await page.route("**/api/journal", (route) => route.fulfill({ json: [] }));
  await page.getByRole("searchbox").filter({ visible: true }).fill("shoulder");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.getByRole("button", { name: "Ask the agent about this" }).click();
  await expect(page.getByPlaceholder("Ask about your injuries")).toHaveValue("shoulder");
  await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeEnabled();
});

test("sources sit beside the answer on a computer and under it on a phone", async ({ page }) => {
  await fakes(page);
  const quote = { note_id: 7, chunk_id: 1, start: 0, end: 4, quote: "Made" };
  await answer(page, done({ answer: "Made-up answer.", citations: [quote] }));
  await page.setViewportSize({ width: 1280, height: 800 });
  await ask(page);
  const sources = page.getByRole("complementary", { name: "Sources" });
  const turn = page.locator(".turn");
  const box = async (of: typeof sources) => (await of.boundingBox())!;
  expect((await box(sources)).x).toBeGreaterThan((await box(turn)).x + (await box(turn)).width);
  await page.setViewportSize({ width: 390, height: 800 });
  expect((await box(sources)).y).toBeGreaterThan((await box(turn)).y);
});

test("saving one field keeps what was corrected elsewhere meanwhile", async ({ page }) => {
  await fakes(page);
  const sent: unknown[] = [];
  await page.route("**/api/notes/7/fields", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: {} });
  });
  await openSearch(page);
  await page.getByRole("button", { name: "Edit details" }).click();
  await expect(page.getByRole("slider", { name: "Pain level", exact: true })).toBeVisible();
  await page.route("**/api/notes/7", (route) => route.fulfill({ json: { ...NOTE, severity: 8 } })); // another page's correction
  await page.getByRole("textbox", { name: "Body part" }).fill("ankle");
  await page.getByRole("button", { name: "Save fixes" }).click();
  await expect.poll(() => sent).toEqual([{ body_part: "ankle", severity: 8, note_date: "2024-03-05" }]);
});

test("a save that fails after its form is closed still says so", async ({ page }) => {
  await fakes(page);
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/api/notes/7/fields", async (route) => {
    await held;
    return route.fulfill({ status: 503, json: { error: "Made-up outage." } });
  });
  await openSearch(page);
  const edit = page.getByRole("button", { name: "Edit details" });
  await edit.click();
  await page.getByRole("slider", { name: "Pain level", exact: true }).fill("6");
  await page.getByRole("button", { name: "Save fixes" }).click();
  await edit.click();
  release();
  await expect(page.getByRole("alert").filter({ visible: true })).toHaveText("Your changes were not saved. Made-up outage.");
});

test("saving a new note keeps an edit that is open below", async ({ page }) => {
  await fakes(page);
  await page.route("**/api/notes", async (route) => {
    const newer = [1, 2, 3, 4, 5].map((n) => ({ ...NOTE, id: 100 + n, text: `Newer ${n}.` }));
    await page.route("**/api/journal", (later) => later.fulfill({ json: [...newer, NOTE] })); // pushes the edited one past five
    return route.fulfill({ json: { note_id: 101, created: true } });
  });
  await page.route("**/api/notes/101", (route) => route.fulfill({ json: { ...NOTE, id: 101 } }));
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByRole("button", { name: "Edit details" }).click();
  const open = page.locator(".results .confirm");
  await open.getByRole("textbox", { name: "Body part" }).fill("ankle");
  await page.getByRole("textbox", { name: "New note" }).fill("Made-up note.");
  await page.getByRole("button", { name: "Save note" }).click();
  await expect(rows(page)).toHaveCount(6);
  await expect(open.getByRole("textbox", { name: "Body part" })).toHaveValue("ankle");
});

test("Delete on an edited note pushed past the first rows still asks", async ({ page }) => {
  await fakes(page);
  await page.route("**/api/notes", async (route) => {
    const newer = [1, 2, 3, 4, 5].map((n) => ({ ...NOTE, id: 100 + n, text: `Newer ${n}.` }));
    await page.route("**/api/journal", (later) => later.fulfill({ json: [...newer, NOTE] }));
    return route.fulfill({ json: { note_id: 101, created: true } });
  });
  await page.route("**/api/notes/101", (route) => route.fulfill({ json: { ...NOTE, id: 101 } }));
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByRole("button", { name: "Edit details" }).click();
  await page.getByRole("textbox", { name: "New note" }).fill("Made-up note.");
  await page.getByRole("button", { name: "Save note" }).click();
  await expect(rows(page)).toHaveCount(6);
  await page.locator(".results li").last().getByRole("button", { name: "Delete this note" }).click();
  await expect(page.getByRole("group", { name: "Delete this note?" })).toBeVisible();
});

test("a long list of remembered facts scrolls and leaves the conversation in view", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  await fakes(page);
  const facts = Array.from({ length: 10 }, (_, id) => ({ id: id + 1, text: `Made-up fact ${id + 1}.`, created_at: "2026-03-01T00:00:00Z" }));
  await page.route("**/api/facts", (route) => route.fulfill({ json: { facts } }));
  await answer(page, done({ answer: "Made-up answer." }));
  await ask(page);
  await page.getByText("What the agent remembers").click();
  await expect(page.getByText("Made-up fact 1.", { exact: true })).toBeVisible();
  expect((await page.locator(".thread").boundingBox())!.height).toBeGreaterThan(150);
});

test("a new note's save that fails after the list closed its form still says so", async ({ page }) => {
  await fakes(page);
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  let saves = 0;
  await page.route("**/api/notes", (route) => route.fulfill({ json: { note_id: 7, created: true } }));
  await page.route("**/api/notes/7/fields", async (route) => {
    if (++saves > 1) return route.fulfill({ json: {} });
    await held;
    return route.fulfill({ status: 503, json: { error: "Made-up outage." } });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByRole("textbox", { name: "New note" }).fill("Made-up note.");
  await page.getByRole("button", { name: "Save note" }).click();
  const added = page.locator(".add-note");
  await added.getByRole("slider", { name: "Pain level", exact: true }).fill("6");
  await added.getByRole("button", { name: "Save fixes" }).click();
  await page.locator(".results").getByRole("button", { name: "Edit details" }).click();
  const row = page.locator(".results .confirm");
  await row.getByRole("slider", { name: "Pain level", exact: true }).fill("5");
  await row.getByRole("button", { name: "Save fixes" }).click();
  await expect(added.locator(".confirm")).toHaveCount(0);
  release();
  await expect(added.getByRole("alert")).toHaveText("Your changes to “Made-up note.” were not saved. Made-up outage.");
});

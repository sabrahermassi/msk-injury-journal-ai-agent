import { expect, test, type Page } from "@playwright/test";
import { answerToday } from "./first-page.ts";

// The doctor summary with made-up facts and picks: no Python, no database, no model.
const note = (note_id: number, note_date: string | null, severity: number | null, cause: string | null = null, side: string | null = "right") => ({
  note_id, note_date, severity, cause, side,
});
const pdf = (document_id: number, doc_date: string | null, fields: object = {}) => ({
  document_id, doc_date, title: `Made-up report ${document_id}`, doc_type: "report", doctor: null, clinic: null,
  diagnosis: null, medications: null, follow_ups: null, side: "right", ...fields,
});
const knee = {
  body_part: "knee", first_date: "2026-03-02", last_date: "2026-04-10", note_count: 3, highest_severity: 8, latest_severity: 3,
  pain_change: { first_date: "2026-03-02", first_severity: 7, latest_date: "2026-04-10", latest_severity: 3, trend: "lower", text: "Made up." },
  notes: [note(1, "2026-03-02", 7), note(2, "2026-03-05", 8, "fell on stairs"), note(3, "2026-04-10", 3)],
  documents: [
    pdf(1, "2026-03-09", { diagnosis: "Ligament sprain", medications: "Ibuprofen" }),
    pdf(2, "2026-04-01", { diagnosis: "ligament sprain ", medications: "Naproxen" }),
  ],
};
const neck = { ...knee, body_part: "neck", note_count: 12, documents: [] };

const pick = (note_id: number, category: string, quote: string) => ({ note_id, note_date: "2026-04-10", category, quote });
const answer = (notes_read: number, highlights: object[], status = "ok") => ({ status, highlights, notes_read, notes_in_range: notes_read, dropped: 0 });

type Asked = { body_part: string; skip: number };

async function open(page: Page, injuries: object[], reply: (asked: Asked) => object = () => answer(3, [])) {
  const asked: Asked[] = [];
  await page.route("**/api/**", (route) => route.abort());
  await answerToday(page);
  await page.route(/\/api\/journal\/summary(\?|$)/, (route) => route.fulfill({ json: { injuries } }));
  await page.route("**/api/journal/summary/highlights", (route) => {
    const body = route.request().postDataJSON() as Asked;
    asked.push(body);
    return route.fulfill({ json: reply(body) });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "Doctor summary" }).click();
  return asked;
}

async function write(page: Page, ...areas: string[]) {
  await page.getByRole("button", { name: /Choose your pain area/ }).click();
  for (const area of areas) await page.getByRole("checkbox", { name: area }).check();
  await page.getByRole("button", { name: "Write my summary" }).click();
}

const part = (page: Page, heading: string) => page.locator(".sum-part").filter({ has: page.getByRole("heading", { name: heading, exact: true }) });

test("the button waits for a choice, and before that the page shows what will come", async ({ page }) => {
  const asked = await open(page, [knee]);
  await expect(page.getByText("What your summary will look like")).toBeVisible();
  await expect(page.getByRole("button", { name: "Write my summary" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Print" })).toHaveCount(0);
  await page.getByRole("button", { name: /Choose your pain area/ }).click();
  await page.getByRole("checkbox", { name: "Knee" }).check();
  await expect(page.getByRole("button", { name: "Write my summary" })).toBeEnabled();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("checkbox")).toHaveCount(0);
  expect(asked).toEqual([]);
});

test("the sheet sorts the facts and your sentences, each with its source", async ({ page }) => {
  await open(page, [knee], () =>
    answer(3, [pick(3, "helped", "Ice eased it."), pick(3, "not_helped", "Heat did nothing."), pick(3, "limit", "I cannot run yet.")]),
  );
  await write(page, "Knee");
  await expect(part(page, "When it started")).toContainText('The first cause I noted was "fell on stairs".');
  await expect(part(page, "Where it hurts")).toContainText("Right side.");
  await expect(part(page, "How it has gone")).toContainText("Pain was 7 out of 10");
  await expect(part(page, "What helped")).toContainText("Ice eased it.");
  await expect(part(page, "What did not help")).toContainText("Heat did nothing.");
  await expect(part(page, "Where I am now")).toContainText(/2026: I cannot run yet\./);
  await expect(part(page, "Tests and diagnosis").locator(".sum-line")).toHaveCount(1); // the same words twice are one line
  await expect(part(page, "Medicines").locator(".sum-line")).toHaveText([/Naproxen/, /Ibuprofen/]); // newest first
  await expect(part(page, "Nothing found for")).toContainText("What I tried: the AI found nothing here. Check your notes.");
  await expect(page.getByRole("article")).not.toContainText(/First recorded|highest pain|Pain was last/); // Quick facts has them
  await expect(page.getByText("8 / 10")).toBeVisible();
  await expect(page.getByText("3 notes, 2 PDFs")).toBeVisible();
  const sources = page.getByRole("complementary", { name: "Sources" });
  await expect(sources.getByRole("listitem").filter({ hasText: "Ice eased it." })).toContainText("Note,");
  await expect(sources.getByRole("link", { name: /Made-up report 1/ })).toHaveAttribute("href", "/api/documents/1/file");
});

test("a source opens its note with the words marked, across a line break", async ({ page }) => {
  await open(page, [knee], () => answer(3, [pick(3, "helped", "Ice eased it.")]));
  await page.route("**/api/notes/3", (route) =>
    route.fulfill({ json: { id: 3, text: "Made-up note. Ice\neased it. End.", body_part: "knee", severity: 3, note_date: "2026-04-10" } }),
  );
  await write(page, "Knee");
  await page.getByRole("button", { name: /Ice eased it\. Note/ }).click();
  await expect(page.locator("mark")).toHaveText(/Ice\s+eased it\./);
  const clicked = page.getByRole("complementary", { name: "Sources" }).getByRole("listitem").filter({ has: page.getByRole("button", { name: /Ice eased it\. Note/ }) });
  await expect(clicked.locator("mark")).toBeVisible(); // the note opens under its own source
  await clicked.getByRole("button", { name: "Close" }).click();
  await expect(page.locator("mark")).toHaveCount(0);
});

test("all notes of every chosen area are read in turn, and only new limits say where you are", async ({ page }) => {
  const asked = await open(page, [knee, neck], ({ body_part, skip }) => {
    if (body_part === "knee") return answer(3, []);
    return skip === 0 ? answer(10, [pick(3, "limit", "I cannot turn.")]) : answer(2, [pick(1, "limit", "I could not sleep.")]);
  });
  await write(page, "Knee", "Neck");
  await expect(part(page, "How it has gone")).toContainText("I could not sleep.");
  await expect(part(page, "Where I am now")).toContainText("I cannot turn.");
  await expect(part(page, "Where I am now")).not.toContainText("I could not sleep.");
  await expect(page.getByRole("heading", { name: "Knee and neck" })).toBeVisible();
  await expect(part(page, "Where it hurts")).toContainText("Neck: right side."); // two areas: each fact says which
  await expect(page.getByRole("heading", { name: "Neck", exact: true })).toBeVisible();
  expect(asked).toEqual([{ body_part: "knee", skip: 0 }, { body_part: "neck", skip: 0 }, { body_part: "neck", skip: 10 }]);
});

test("you can remove a line, and paper has the quick facts and no buttons", async ({ page }) => {
  await open(page, [knee]);
  await write(page, "Knee");
  await page.getByRole("button", { name: /^Remove: Right side/ }).click();
  await expect(part(page, "Where it hurts")).toHaveCount(0);
  await expect(part(page, "Nothing found for")).not.toContainText("Where it hurts");
  await page.getByRole("button", { name: "Undo remove" }).click();
  await expect(part(page, "Where it hurts")).toContainText("Right side.");
  await expect(page.getByRole("button", { name: "Undo remove" })).toHaveCount(0);
  const cross = await page.getByRole("button", { name: /^Remove: Right side/ }).boundingBox();
  expect(Math.min(cross!.width, cross!.height)).toBeGreaterThanOrEqual(24);
  await page.setViewportSize({ width: 390, height: 800 });
  const boxes = await page.getByRole("button", { name: /^Remove:/ }).evaluateAll((all) => all.map((b) => b.getBoundingClientRect().toJSON()));
  expect(boxes.every((box) => box.width >= 44 && box.height >= 44)).toBe(true);
  expect(boxes.every((box, at) => at === 0 || box.top >= boxes[at - 1].bottom)).toBe(true); // no target covers the next
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.getByRole("button", { name: /^Remove: Right side/ }).click();
  await page.emulateMedia({ media: "print" });
  await expect(part(page, "Where it hurts")).toBeHidden(); // its only line was removed, so no empty heading on paper
  await expect(page.getByRole("complementary", { name: "Sources" })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Remove:/ }).first()).toBeHidden();
  const top = async (name: string) => (await page.getByRole("heading", { name, exact: true }).boundingBox())!.y;
  expect(await top("Quick facts")).toBeLessThan(await top("Knee")); // facts, then the sheet, then the sources
  expect(await top("Knee")).toBeLessThan((await page.getByRole("complementary", { name: "Sources" }).boundingBox())!.y);
});

test("on a phone, a source with no quoted words still brings its note into view", async ({ page }) => {
  await open(page, [knee]);
  await page.route("**/api/notes/1", (route) =>
    route.fulfill({ json: { id: 1, text: "Made-up first note.", body_part: "knee", severity: 7, note_date: "2026-03-02" } }),
  );
  await write(page, "Knee");
  await page.setViewportSize({ width: 390, height: 600 });
  await part(page, "Where it hurts").getByRole("button", { name: /^Source/ }).click();
  await expect(page.getByText("Made-up first note.")).toBeInViewport();
});

test("picks that could not be checked are said, not shown", async ({ page }) => {
  await open(page, [knee], () => answer(3, [], "could_not_check"));
  await write(page, "Knee");
  await expect(page.getByText("could not be checked against your notes")).toBeVisible();
});

test("a failed reading keeps the facts and offers to try again", async ({ page }) => {
  await open(page, [knee]);
  await page.route("**/api/journal/summary/highlights", (route) => route.fulfill({ status: 503, json: { error: "Made-up outage." } }));
  await write(page, "Knee");
  await expect(page.getByRole("alert")).toContainText("Made-up outage.");
  await expect(page.getByText("the AI found nothing here")).toHaveCount(0);
  await expect(part(page, "When it started")).toContainText("fell on stairs");
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
});

test("notes with no body part are not offered, and the page says so", async ({ page }) => {
  await open(page, [{ ...knee, body_part: null }]);
  await expect(page.getByText("3 notes name no body part, so they are not in any summary.")).toBeVisible();
  await expect(page.getByRole("button", { name: /Choose your pain area/ })).toBeDisabled();
});

test("on a phone, the open list of pain areas does not cover the button", async ({ page }) => {
  await open(page, [knee]);
  await page.setViewportSize({ width: 390, height: 800 });
  await page.getByRole("button", { name: /Choose your pain area/ }).click();
  await page.getByRole("checkbox", { name: "Knee" }).check();
  await page.getByRole("button", { name: "Write my summary" }).click({ timeout: 3000 });
  await expect(part(page, "When it started")).toBeVisible();
});

test("the list of pain areas closes on a click elsewhere and on tabbing out", async ({ page }) => {
  await open(page, [knee]);
  const picker = page.getByRole("button", { name: /Choose your pain area/ });
  await picker.click();
  await page.getByRole("heading", { name: "Doctor summary" }).click();
  await expect(page.getByRole("checkbox")).toHaveCount(0);
  await picker.click();
  await page.getByRole("checkbox", { name: "Knee" }).focus();
  await page.keyboard.press("Space"); // ticked, so the button after the list can take the focus
  await page.keyboard.press("Tab");
  await expect(page.getByRole("checkbox")).toHaveCount(0);
});

test("on a narrow phone, Print sits beside the title without covering it", async ({ page }) => {
  await open(page, [knee]);
  await write(page, "Knee");
  await page.setViewportSize({ width: 320, height: 700 });
  const print = (await page.getByRole("button", { name: "Print" }).boundingBox())!;
  const words = await page.getByRole("heading", { name: "Doctor summary" }).evaluate((h) => {
    const range = document.createRange();
    range.selectNodeContents(h);
    return Math.max(...[...range.getClientRects()].map((box) => box.right));
  });
  expect(words).toBeLessThanOrEqual(print.x);
});

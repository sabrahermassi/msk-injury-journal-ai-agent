import { expect, test } from "@playwright/test";
import { answerToday } from "./first-page.ts";

// The API is answered here with made-up data: no Python, no database, no model.
const pdf = (id: number, body_part: string | null) => ({
  id,
  title: `made-up-${id}.pdf`,
  page_count: 1,
  doc_date: `2024-03-0${id}`,
  doctor: null,
  clinic: null,
  diagnosis: null,
  medications: null,
  follow_ups: null,
  body_part,
  doc_type: "report",
});
const DOCUMENTS = [pdf(4, "knee"), pdf(3, "Right knee"), pdf(2, "ankle"), pdf(1, null)];
const NOTE = { id: 7, text: "Right knee sore after the run.", body_part: "right knee", severity: 3, note_date: "2024-03-05", score: null };

test("the body part filter finds PDFs with a longer name, as it does for notes", async ({ page }) => {
  const unexpected: string[] = [];
  const searched: unknown[] = [];
  await page.route("**/api/**", (route) => {
    unexpected.push(route.request().url());
    return route.abort();
  });
  await answerToday(page);
  await page.route("**/api/documents", (route) => route.fulfill({ json: { documents: DOCUMENTS } }));
  await page.route("**/api/journal/body-parts", (route) => route.fulfill({ json: ["right knee"] }));
  await page.route("**/api/journal", (route) => {
    searched.push(route.request().postDataJSON());
    return route.fulfill({ json: [NOTE] });
  });

  await page.goto("/");
  await expect(page.locator(".recent li")).toHaveCount(1);
  searched.length = 0; // Your progress, the first page, lists the notes too
  await page.getByRole("navigation").getByRole("button", { name: "Search" }).click();
  await expect(page.getByRole("heading", { name: "Latest entries" })).toBeVisible();
  searched.length = 0; // so does Search, before any search

  const parts = page.locator(".results .part");
  const search = page.locator(".search").getByRole("button", { name: "Search" });
  const bodyPart = page.getByRole("combobox", { name: "Body part" });

  await bodyPart.selectOption("knee");
  await expect(page.getByText("Body part also finds longer names, so knee finds right knee.")).toBeVisible();
  await search.click();
  await expect(parts).toHaveText(["Right knee", "Knee", "Right knee"]); // the note, then the 2 PDFs

  await bodyPart.selectOption("right knee"); // the case does not matter, and a shorter name is not found
  await search.click();
  await expect(parts).toHaveText(["Right knee", "Right knee"]);

  // "Any": the page needs one filter before it searches, so an early date is set.
  await bodyPart.selectOption("");
  await page.getByRole("combobox", { name: "Date" }).selectOption("own");
  await page.getByRole("textbox", { name: "From" }).fill("2024-01-01");
  await search.click();
  await expect(parts).toHaveText(["Right knee", "Knee", "Right knee", "Ankle", "Body part unknown"]);

  expect(searched).toEqual([
    { filters: { body_part: "knee" } },
    { filters: { body_part: "right knee" } },
    { filters: { date_from: "2024-01-01" } },
  ]);
  expect(unexpected).toEqual([]);
});

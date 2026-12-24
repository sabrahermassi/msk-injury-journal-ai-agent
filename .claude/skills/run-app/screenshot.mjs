// Refuses every request that would save something. Run it from the root; SKILL.md says how to start the app first.
// node .claude/skills/run-app/screenshot.mjs <page> <file.png> [--ask "<question>"] [--steps <file.mjs>] [--phone]
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";

const { chromium } = createRequire(resolve("web/package.json"))("@playwright/test");

const PAGES = { today: "Your progress", ask: "Ask your journal", new: "New entry", journal: "Search your journal", pdf: "New entry", summary: "Doctor summary" };
// The only requests besides GET that save no note, PDF or fact. A new route is refused until it is added here.
const READS = ["/api/agent/stream", "/api/journal", "/api/journal/summary/highlights"];
const ANSWER_MS = 120_000; // the agent has 90 s for an answer

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: { ask: { type: "string" }, steps: { type: "string" }, phone: { type: "boolean" } },
});
const [name, file] = positionals;
if (!(name in PAGES) || !file || (values.ask && name !== "ask")) {
  console.error(`Usage: screenshot.mjs <${Object.keys(PAGES).join("|")}> <file.png> [--ask "<question>", on the ask page] [--steps <file.mjs>] [--phone]`);
  process.exit(2);
}

const browser = await chromium.launch();
try {
  const context = await browser.newContext({ viewport: values.phone ? { width: 390, height: 844 } : { width: 1280, height: 900 } });
  const refused = [];
  await context.route("**/api/**", (route) => {
    const request = route.request();
    if (request.method() === "GET" || (request.method() === "POST" && READS.includes(new URL(request.url()).pathname))) return route.continue();
    refused.push(`${request.method()} ${new URL(request.url()).pathname}`);
    return route.abort();
  });
  const page = await context.newPage();
  await page.goto("http://localhost:5173");
  if (name !== "today") {
    if (values.phone) await page.getByRole("button", { name: "Menu" }).click();
    // New entry starts with a "+", and Ask ends with its tag.
    await page.getByRole("button", { name: PAGES[name], exact: !["new", "pdf", "ask"].includes(name) }).first().click();
    if (name === "pdf") await page.getByRole("button", { name: "Upload a PDF" }).click();
  }
  if (values.ask) {
    const answer = page.waitForResponse("**/api/agent/stream", { timeout: ANSWER_MS });
    await page.getByPlaceholder("Ask about your injuries").fill(values.ask);
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await (await answer).finished();
    await page.locator(".thinking, .answer.draft").first().waitFor({ state: "detached", timeout: ANSWER_MS });
  }
  if (values.steps) await (await import(pathToFileURL(resolve(values.steps)).href)).default(page);
  await page.waitForLoadState("networkidle");
  await page.screenshot({ path: file, fullPage: true });
  console.log(`Saved ${resolve(file)}`);
  if (refused.length) console.log(`Refused, because it would save something: ${refused.join(", ")}`);
} finally {
  await browser.close();
}

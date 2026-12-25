import { expect, test, type Page } from "@playwright/test";
import { answerToday, openAsk } from "./first-page.ts";

const EMAIL = "name@example.com";
const PASSWORD = "correct horse battery";
const LOGGED_OUT = { status: 401, json: { error: "You are not logged in. Log in and try again.", code: "no_session" } };

// A made-up API that remembers whether this browser is logged in, and what it was sent.
async function api(page: Page, loggedIn: boolean) {
  const state = { loggedIn, sent: [] as { path: string; body: unknown }[] };
  await page.route("**/api/**", (route) => route.abort());
  await answerToday(page);
  await page.route("**/api/auth/**", (route) => {
    const path = new URL(route.request().url()).pathname.replace("/api/auth/", "");
    if (path === "me") return route.fulfill(state.loggedIn ? { json: { email: EMAIL } } : LOGGED_OUT);
    const body = route.request().postDataJSON();
    state.sent.push({ path, body });
    if (path === "login" && body.password !== PASSWORD) {
      return route.fulfill({ status: 401, json: { error: "The email or the password is wrong. Try again, or ask for a reset link.", code: "bad_login" } });
    }
    if (body?.code === "used") {
      return route.fulfill({ status: 400, json: { error: "This link does not work: it was used or it ended. Ask for a new one.", code: "bad_link" } });
    }
    state.loggedIn = path === "login" || path === "invite";
    return route.fulfill({ status: 204 });
  });
  return state;
}

const logInPage = (page: Page) => page.getByRole("heading", { name: "Log in" });
const progress = (page: Page) => page.getByRole("button", { name: "Your progress" });
const settings = (page: Page) => page.getByRole("button", { name: "Settings" });
const settingsPage = (page: Page) => page.getByRole("heading", { name: "Settings" });

test("a wrong password says so, the right one opens the app, and log out closes it", async ({ page }) => {
  const state = await api(page, false);
  await page.goto("/");
  await expect(logInPage(page)).toBeVisible();
  await expect(progress(page)).toHaveCount(0);

  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password", { exact: true }).fill("wrong");
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.getByRole("alert")).toHaveText("The email or the password is wrong. Try again, or ask for a reset link.");
  await expect(page.getByLabel("Email")).toHaveValue(EMAIL);

  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.keyboard.press("Enter");
  await expect(progress(page)).toBeVisible();

  await settings(page).click();
  await expect(page.getByText(EMAIL)).toBeVisible();
  await page.getByRole("button", { name: "Log out", exact: true }).click();
  await expect(logInPage(page)).toBeVisible();
  await expect(page.getByText(EMAIL)).toHaveCount(0);
  expect(state.sent.map((call) => call.path)).toEqual(["login", "login", "logout"]);
});

test("log out with a server error does not claim you are still logged in", async ({ page }) => {
  await api(page, true);
  await page.route("**/api/auth/logout", (route) => route.fulfill({ status: 502, json: { error: "x" } }));
  await page.goto("/");
  await settings(page).click();
  await page.getByRole("button", { name: "Log out", exact: true }).click();
  await expect(page.getByRole("alert")).toHaveText("Logging out could not be confirmed, so you may still be logged in. Try again.");
  await expect(settingsPage(page)).toBeVisible();
});

test("log out everywhere ends every session", async ({ page }) => {
  const state = await api(page, true);
  await page.goto("/");
  await settings(page).click();
  await page.getByRole("button", { name: "Log out everywhere" }).click();
  await expect(logInPage(page)).toBeVisible();
  expect(state.sent.map((call) => call.path)).toEqual(["logout-all"]);
});

test("log out everywhere with a server error does not claim you are still logged in", async ({ page }) => {
  await api(page, true);
  await page.route("**/api/auth/logout-all", (route) => route.fulfill({ status: 502, json: { error: "x" } }));
  await page.goto("/");
  await settings(page).click();
  await page.getByRole("button", { name: "Log out everywhere" }).click();
  await expect(page.getByRole("alert")).toHaveText("Logging out could not be confirmed, so you may still be logged in. Try again.");
  await expect(settingsPage(page)).toBeVisible();
});

test("a log out that timed out says what is wrong and that you may still be logged in", async ({ page }) => {
  await api(page, true);
  await page.route("**/api/auth/logout-all", (route) => route.fulfill({ status: 504, json: { error: "It took too long." } }));
  await page.goto("/");
  await settings(page).click();
  await page.getByRole("button", { name: "Log out everywhere" }).click();
  await expect(page.getByRole("alert")).toHaveText("Logging out could not be confirmed, so you may still be logged in. It took too long.");
});

test("a log out that loses the connection, and finishes on another page, still says so", async ({ page }) => {
  await api(page, true);
  let drop = () => {};
  const dropped = new Promise<void>((resolve) => (drop = resolve));
  await page.route("**/api/auth/logout-all", async (route) => {
    await dropped;
    return route.abort();
  });
  await page.goto("/");
  await settings(page).click();
  await page.getByRole("button", { name: "Log out everywhere" }).click();
  await progress(page).click();
  const failed = page.waitForEvent("requestfailed");
  drop();
  await failed;
  await settings(page).click();
  await expect(page.getByRole("alert")).toHaveText("The connection was lost, so you may still be logged in. Try again.");
});

test("cancel on the delete page goes back to Settings", async ({ page }) => {
  await api(page, true);
  await page.goto("/");
  await settings(page).click();
  await page.getByRole("button", { name: "Delete my account" }).click();
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(settingsPage(page)).toBeVisible();
});

// One call of each kind: a page that loads, a save, a question. With the page to open while the session still works.
const CALLS: [string, string | null, (page: Page) => Promise<void>][] = [
  ["Search", null, async (page) => page.getByRole("button", { name: "Search your journal" }).click()],
  ["saving a note", "New entry", async (page) => {
    await page.getByLabel("New note").fill("Made-up note.");
    await page.getByRole("button", { name: "Save note" }).click();
  }],
  ["a question", "Ask your journal", async (page) => {
    await page.getByPlaceholder(/Ask about/).fill("How is my knee?");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
  }],
];
for (const [name, first, act] of CALLS) {
  test(`a session that ended leads to log in, from ${name}, and nothing stays on the page`, async ({ page }) => {
    await api(page, true);
    await page.goto("/");
    await expect(progress(page)).toBeVisible();
    if (first) await page.getByRole("button", { name: first }).click();
    await page.waitForLoadState("networkidle"); // so the click below, and no earlier call, is what finds the session ended
    await page.route(/\/api\/(?!auth)/, (route) => route.fulfill(LOGGED_OUT));
    await act(page);
    await expect(logInPage(page)).toBeVisible();
    await expect(page.getByRole("status")).toHaveText("You were logged out. Log in again.");
    await expect(page.locator(".app")).toHaveCount(0);
  });
}

test("an emergency message stays on the page when the session ended", async ({ page }) => {
  await api(page, true);
  await openAsk(page);
  const message = "Call the emergency number now.";
  const events = [{ type: "emergency", level: "medical", message }, { type: "error", message: LOGGED_OUT.json.error }];
  await page.route("**/api/agent/stream", (route) =>
    route.fulfill({ contentType: "text/event-stream", body: events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join("") }));
  await page.getByPlaceholder(/Ask about/).fill("I can't feel my leg");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByText(message)).toBeVisible();
  await expect(logInPage(page)).toHaveCount(0);
});

test("an invite link makes the account, and its code never leaves in an address", async ({ page }) => {
  const addresses: string[] = [];
  page.on("request", (request) => addresses.push(request.url(), request.headers()["referer"] ?? ""));
  const state = await api(page, false);
  await page.goto("/invite#the-code");
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Choose a password").fill("too short");
  await page.getByRole("button", { name: "Create account" }).click();
  expect(state.sent).toEqual([]);

  await page.getByLabel("Choose a password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(progress(page)).toBeVisible();
  expect(state.sent).toEqual([{ path: "invite", body: { code: "the-code", email: EMAIL, password: PASSWORD } }]);
  expect(new URL(page.url()).pathname + new URL(page.url()).hash).toBe("/");
  expect(addresses.join()).not.toContain("the-code");
});

test("a used reset link is refused, a good one opened in the same tab works, and leads to log in", async ({ page }) => {
  const state = await api(page, true); // logged in already: the link still shows its own page
  await page.goto("/reset#used");
  await page.getByLabel("New password").fill(PASSWORD);
  await page.getByRole("button", { name: "Save new password" }).click();
  await expect(page.getByRole("alert")).toContainText("Ask for a new one.");

  await page.evaluate(() => { window.location.hash = "good"; });
  await page.getByRole("button", { name: "Save new password" }).click();
  await expect(page.getByRole("status")).toHaveText("Your password is changed. Log in with the new one.");
  await expect(logInPage(page)).toBeVisible();
  expect(state.sent.at(-1)).toEqual({ path: "reset", body: { code: "good", password: PASSWORD } });
});

test("the app says so when the API is down, and tries again", async ({ page }) => {
  const state = await api(page, true);
  let down = true;
  await page.route("**/api/auth/me", (route) =>
    down ? route.fulfill({ status: 503, json: { error: "The journal is unavailable." } }) : route.fallback());
  await page.goto("/");
  await expect(page.getByRole("alert")).toContainText("The journal is unavailable.");
  down = false;
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(progress(page)).toBeVisible();
  expect(state.sent).toEqual([]);
});

// Two tabs of one browser share the cookie, so the made-up API is shared too.
test("a second tab leaves the app when the first logs out, and when another account logs in", async ({ context }) => {
  const account = { email: EMAIL as string | null };
  await context.route("**/api/**", (route) => route.abort());
  const tabs = [await context.newPage(), await context.newPage()];
  for (const tab of tabs) await answerToday(tab);
  await context.route("**/api/auth/**", (route) => {
    const path = new URL(route.request().url()).pathname.replace("/api/auth/", "");
    if (path === "me") return route.fulfill(account.email ? { json: { email: account.email } } : LOGGED_OUT);
    account.email = path === "logout" ? null : route.request().postDataJSON().email;
    return route.fulfill({ status: 204 });
  });
  for (const tab of tabs) await tab.unroute("**/api/auth/me");
  const [first, second] = tabs;
  await first.goto("/");
  await second.goto("/");
  await settings(second).click();
  await expect(second.getByText(EMAIL)).toBeVisible();

  await settings(first).click();
  await first.getByRole("button", { name: "Log out", exact: true }).click();
  await expect(logInPage(second)).toBeVisible();
  await expect(second.locator(".app")).toHaveCount(0);

  await second.getByLabel("Email").fill(EMAIL);
  await second.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await second.getByRole("button", { name: "Log in" }).click();
  await settings(second).click();
  await expect(second.getByText(EMAIL)).toBeVisible();
  account.email = null; // the session ends, and nobody has told the second tab
  await first.goto("/");
  await first.getByLabel("Email").fill("other@example.com");
  await first.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await first.getByRole("button", { name: "Log in" }).click();
  await expect(settingsPage(second)).toHaveCount(0); // the app started again for the new account
  await settings(second).click();
  await expect(second.getByText("other@example.com")).toBeVisible();
  await expect(second.getByText(EMAIL)).toHaveCount(0);
});

test("PDFs still waiting are not sent after log out", async ({ page }) => {
  await api(page, true);
  let uploads = 0;
  let finishFirst = () => {};
  const first = new Promise<void>((resolve) => (finishFirst = resolve));
  await page.route("**/api/documents", async (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: { documents: [] } });
    uploads += 1;
    await first;
    return route.fulfill({ status: 503, json: { error: "x" } });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "New entry" }).click();
  await page.getByRole("button", { name: "Upload a PDF" }).click();
  const pdf = (name: string) => ({ name, mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4") });
  await page.locator('input[type="file"]').setInputFiles([pdf("a.pdf"), pdf("b.pdf")]);
  await expect.poll(() => uploads).toBe(1);

  await settings(page).click();
  await page.getByRole("button", { name: "Log out", exact: true }).click();
  await expect(logInPage(page)).toBeVisible();
  const answered = page.waitForResponse("**/api/documents");
  finishFirst();
  await answered;
  await page.waitForTimeout(300); // nothing to wait for: the second file must never be sent
  expect(uploads).toBe(1);
});

test("a late logged-out answer from an earlier log in does not end the new one", async ({ page }) => {
  await api(page, true);
  let answerLate = () => {};
  const late = new Promise<void>((resolve) => (answerLate = resolve));
  let asked = 0;
  let loggedInAgain = false;
  await page.goto("/");
  await expect(progress(page)).toBeVisible();
  await page.waitForLoadState("networkidle");
  await page.route("**/api/journal/body-parts", async (route) => {
    asked += 1;
    if (loggedInAgain) return route.fulfill({ json: [] });
    await late;
    return route.fulfill(LOGGED_OUT);
  });
  await page.getByRole("button", { name: "Search your journal" }).click();
  await expect.poll(() => asked).toBeGreaterThan(0);
  await settings(page).click();
  await page.getByRole("button", { name: "Log out", exact: true }).click();
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(progress(page)).toBeVisible();
  loggedInAgain = true;
  const answered = page.waitForResponse((response) => response.url().endsWith("/api/journal/body-parts") && response.status() === 401);
  answerLate();
  await answered;
  await page.waitForTimeout(300);
  await expect(progress(page)).toBeVisible();
});

test("another tab leaves the old account even when the check after the invite fails", async ({ context }) => {
  const account = { email: EMAIL, down: false };
  await context.route("**/api/**", (route) => route.abort());
  const first = await context.newPage();
  const second = await context.newPage();
  for (const tab of [first, second]) await answerToday(tab);
  for (const tab of [first, second]) await tab.unroute("**/api/auth/me");
  await context.route("**/api/auth/**", (route) => {
    if (route.request().url().endsWith("/me")) {
      return route.fulfill(account.down ? { status: 503, json: { error: "The journal is unavailable." } } : { json: { email: account.email } });
    }
    account.email = route.request().postDataJSON().email;
    account.down = true;
    return route.fulfill({ status: 204 });
  });
  await first.goto("/");
  await settings(first).click();
  await expect(first.getByText(EMAIL)).toBeVisible();
  await second.goto("/invite#the-code");
  await second.getByLabel("Email").fill("other@example.com");
  await second.getByLabel("Choose a password").fill(PASSWORD);
  await second.getByRole("button", { name: "Create account" }).click();
  await expect(first.locator(".app")).toHaveCount(0);
  await expect(first.getByText(EMAIL)).toHaveCount(0);
});

test("a tab still loading asks again when another account logs in meanwhile", async ({ context }) => {
  const account = { email: EMAIL };
  let holding = false;
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  let waiting = 0;
  await context.route("**/api/**", (route) => route.abort());
  const first = await context.newPage();
  const second = await context.newPage();
  for (const tab of [first, second]) await answerToday(tab);
  for (const tab of [first, second]) await tab.unroute("**/api/auth/me");
  await context.route("**/api/auth/**", async (route) => {
    if (!route.request().url().endsWith("/me")) {
      account.email = route.request().postDataJSON().email;
      return route.fulfill({ status: 204 });
    }
    const email = account.email; // an answer tells who was logged in when it was asked
    if (holding && route.request().frame().page() === first) {
      waiting += 1;
      await held;
    }
    return route.fulfill({ json: { email } });
  });
  await second.goto("/invite#the-code");
  holding = true;
  await first.goto("/");
  await expect.poll(() => waiting).toBeGreaterThan(0);
  holding = false;
  await second.getByLabel("Email").fill("other@example.com");
  await second.getByLabel("Choose a password").fill(PASSWORD);
  await second.getByRole("button", { name: "Create account" }).click();
  await settings(second).click();
  await expect(second.getByText("other@example.com")).toBeVisible();
  release();
  await settings(first).click();
  await expect(first.getByText("other@example.com")).toBeVisible();
  await expect(first.getByText(EMAIL)).toHaveCount(0);
});

test("deleting the account asks for the password, then leaves the app", async ({ page }) => {
  await api(page, true);
  const sent: unknown[] = [];
  await page.route("**/api/account/delete", (route) => {
    const body = route.request().postDataJSON();
    sent.push(body);
    if (body.password !== PASSWORD) {
      return route.fulfill({ status: 403, json: { error: "The password is wrong. Nothing was deleted.", code: "wrong_password" } });
    }
    return route.fulfill({ status: 204 });
  });
  await page.goto("/");
  await settings(page).click();
  await page.getByRole("button", { name: "Delete my account" }).click();
  await expect(page.getByText("Backups are kept 30 days.")).toBeVisible();

  await page.getByLabel("Your password").fill("wrong");
  await page.getByRole("button", { name: "Delete everything" }).click();
  await expect(page.getByRole("alert")).toHaveText("The password is wrong. Nothing was deleted.");
  await expect(progress(page)).toBeVisible();

  await page.getByLabel("Your password").fill(PASSWORD);
  await page.getByRole("button", { name: "Delete everything" }).click();
  await expect(logInPage(page)).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("Your account is deleted.");
  expect(sent).toEqual([{ password: "wrong" }, { password: PASSWORD }]);
});

test("a wide screen says what the app does beside the form, and a phone shows only the form", async ({ page }) => {
  await api(page, false);
  await page.goto("/");
  const headline = page.getByText("Your injuries, remembered.");
  const lastPoint = page.getByRole("listitem").filter({ hasText: "You stay in charge" });
  await expect(headline).toBeVisible();
  await expect(lastPoint).toHaveCSS("animation-delay", "0.9s"); // the pieces arrive one after another
  await expect(page.locator(".account main")).toHaveCSS("animation-delay", "0s"); // the form does not wait
  await expect(page.locator(".account-form")).toHaveCSS("position", "static"); // not the Ask page's sticky column

  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect(lastPoint).toHaveCSS("animation-name", "none");

  await page.setViewportSize({ width: 390, height: 844 });
  await expect(headline).toBeHidden();
  await expect(page.getByText("MSK Injury Journal").filter({ visible: true })).toHaveCount(1);
  await expect(page.getByLabel("Email")).toBeVisible();
});

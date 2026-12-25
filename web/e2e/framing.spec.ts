/// <reference lib="dom" />
import { expect, test } from "@playwright/test";
import { answerToday } from "./first-page.ts";

// A framed app could be hidden under another page's buttons, so a click meant for that page lands on Delete or Confirm.
test("the app cannot be shown in a frame", async ({ page }) => {
  await page.route("**/api/**", (route) => route.abort()); // never reach an app that is really running
  const response = await page.goto("/");
  expect.soft(response?.headers()["content-security-policy"] ?? "").toContain("frame-ancestors 'none'");

  const loadedInFrame = await page.evaluate(
    () =>
      new Promise<boolean>((done) => {
        const frame = document.createElement("iframe");
        frame.onload = () => done(Boolean(frame.contentDocument?.getElementById("root")));
        frame.src = "/";
        document.body.append(frame);
      }),
  );
  expect(loadedInFrame).toBe(false);
});

test("a page runs no script but the app's own, and sends no address to others", async ({ page }) => {
  await page.route("**/api/**", (route) => route.abort());
  await answerToday(page);
  const blocked: string[] = [];
  await page.exposeFunction("onBlocked", (directive: string) => blocked.push(directive));
  await page.addInitScript(() =>
    document.addEventListener("securitypolicyviolation", (event) =>
      (window as unknown as { onBlocked: (directive: string) => void }).onBlocked(event.effectiveDirective)));
  for (const path of ["/", "/invite", "/reset"]) {
    const headers = (await page.goto(path))?.headers() ?? {};
    expect(headers).toMatchObject({ "referrer-policy": "no-referrer", "x-content-type-options": "nosniff" });
    expect(headers["content-security-policy"]).toContain("default-src 'self'");
  }
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Your progress" })).toBeVisible();
  expect(blocked).toEqual([]); // the app itself needs nothing the policy refuses

  const ran = await page.evaluate(async () => {
    const script = document.createElement("script");
    script.textContent = "window.injected = true";
    document.body.append(script);
    return "injected" in window;
  });
  expect(ran).toBe(false);
  await expect.poll(() => blocked).toEqual(["script-src-elem"]);
});

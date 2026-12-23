/// <reference lib="dom" />
import { expect, test } from "@playwright/test";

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

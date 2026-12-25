import { afterEach, describe, expect, it, vi } from "vitest";
import { createApp } from "../src/app.js";
import { fromPage } from "./from-page.js";

afterEach(() => vi.restoreAllMocks());

const askNotes = { note: vi.fn(), save: vi.fn(), fixFields: vi.fn(), remove: vi.fn() };

const send = (body: string) => fromPage(createApp({ askNotes })).post("/api/notes").set("Content-Type", "application/json").send(body);

describe("A body the API can't read", () => {
  it("answers broken JSON with a JSON 400, and never logs the body", async () => {
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    const response = await send('{"text": "my knee hurts');
    expect(response.status).toBe(400);
    expect(response.body).toEqual({ error: "The request is not valid JSON." });
    expect(log).not.toHaveBeenCalled();
    expect(askNotes.save).not.toHaveBeenCalled();
  });

  it("answers a body that is too large with a JSON 413", async () => {
    const response = await send(JSON.stringify({ text: "a".repeat(100 * 1024) })); // Express's limit is 100 KB
    expect(response.status).toBe(413);
    expect(response.body).toEqual({ error: "The request is too large." });
    expect(askNotes.save).not.toHaveBeenCalled();
  });
});

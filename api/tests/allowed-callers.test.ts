import request from "supertest";
import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
});

// A real save route behind the check. An empty note passes the check and fails the usual body check (400).
const SERVED = 400;

async function save(headers: Record<string, string>, settings: Record<string, string> = {}, body = '{"text": ""}') {
  vi.stubEnv("ALLOWED_HOSTS", settings.hosts);
  vi.stubEnv("ALLOWED_ORIGINS", settings.origins);
  vi.resetModules(); // the settings are read when the files are loaded
  const { createApp } = await import("../src/app.js");
  const askNotes = { note: vi.fn(), save: vi.fn(), fixFields: vi.fn(), remove: vi.fn() };
  return request(createApp({ askNotes })).post("/api/notes").set({ "Content-Type": "application/json", Origin: "http://localhost:5173", ...headers }).send(body);
}

describe("Who may call the API", () => {
  it.each(["evil.example", "evil.example:3000", "localhost.evil.example", "[::1]:3000"])("refuses the foreign host %s", async (host) => {
    const response = await save({ Host: host });
    expect(response.status).toBe(403);
    expect(response.body.error).toContain("ALLOWED_HOSTS");
  });

  it.each(["https://evil.example", "http://localhost:3000", "http://localhost:5173.evil.example", "null"])("refuses the foreign origin %s", async (origin) => {
    const response = await save({ Origin: origin });
    expect(response.status).toBe(403);
    expect(response.body.error).toContain("ALLOWED_ORIGINS");
  });

  it.each(["localhost", "localhost:3000", "127.0.0.1:9999", "LOCALHOST:3000"])("serves its own host %s", async (host) => {
    expect((await save({ Host: host })).status).toBe(SERVED);
  });

  it.each(["http://localhost:5173", "http://127.0.0.1:5173"])("serves its own page %s", async (origin) => {
    expect((await save({ Origin: origin })).status).toBe(SERVED);
  });

  it("refuses a write that names no page, before the body is read, and serves a read", async () => {
    const { createApp } = await import("../src/app.js");
    const askNotes = { note: vi.fn(async () => null), save: vi.fn(), fixFields: vi.fn(), remove: vi.fn() };
    const app = createApp({ askNotes });
    const writes = [
      request(app).post("/api/notes").set("Content-Type", "application/json").send("{broken"),
      request(app).put("/api/notes/5/fields").send({}),
      request(app).delete("/api/notes/5"),
    ];
    for (const response of await Promise.all(writes)) {
      expect(response.status).toBe(403);
      expect(response.body.error).toContain("which page");
    }
    expect(askNotes.remove).not.toHaveBeenCalled();
    expect((await request(app).get("/api/notes/5")).status).toBe(404);
  });

  it("refuses before the body is read", async () => {
    // Read first, this body would fail as broken JSON (400), not as a foreign website (403).
    expect((await save({ Origin: "https://evil.example" }, {}, "{broken")).status).toBe(403);
  });

  it("serves a host and an origin added in the settings", async () => {
    const settings = { hosts: "localhost, Journal.example", origins: "http://localhost:5173, https://journal.example" };
    expect((await save({ Host: "journal.example", Origin: "https://journal.example" }, settings)).status).toBe(SERVED);
    expect((await save({ Host: "evil.example" }, settings)).status).toBe(403);
  });

  it.each(["", "   ", " , ,"])("keeps the default when a setting is empty (%j)", async (value) => {
    const settings = { hosts: value, origins: value };
    expect((await save({ Host: "localhost:3000", Origin: "http://localhost:5173" }, settings)).status).toBe(SERVED);
    expect((await save({ Host: "evil.example" }, settings)).status).toBe(403);
    expect((await save({ Origin: "https://evil.example" }, settings)).status).toBe(403);
  });
});

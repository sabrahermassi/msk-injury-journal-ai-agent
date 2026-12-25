import type request from "supertest";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { agentClient } from "../src/agent/python-client.js";
import { authClient } from "../src/auth/python-client.js";
import { askNotesClient } from "../src/ask-notes/python-client.js";
import { createApp } from "../src/app.js";
import { documentsClient } from "../src/documents/python-client.js";
import { journalClient } from "../src/journal/python-client.js";
import { fromPage } from "./from-page.js";

// The real clients and routes, with a fake Python behind fetch.
const app = createApp({ auth: authClient, journal: journalClient, askNotes: askNotesClient, agent: agentClient, documents: documentsClient });
const MESSAGE = "You are not logged in. Log in and try again.";
const FIELDS = { doc_date: null, doctor: null, clinic: null, diagnosis: null, medications: null, follow_ups: null, body_part: null, doc_type: null };
const CHAT = "11111111-1111-4111-8111-111111111111";
const KEY = "22222222-2222-4222-8222-222222222222";

let sent: (string | null)[]; // the X-Session-Id of each call to Python

function pythonAnswers(status: number, body: unknown): void {
  vi.stubGlobal("fetch", vi.fn(async (_url: string, init: RequestInit) => {
    sent.push(new Headers(init.headers).get("X-Session-Id"));
    return new Response(JSON.stringify(body), { status });
  }));
}

beforeEach(() => {
  sent = [];
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const ROUTES: [string, () => request.Test][] = [
  ["deleting the account", () => fromPage(app).post("/api/account/delete").send({ password: "x" })],
  ["who am I", () => fromPage(app).get("/api/auth/me")],
  ["log out", () => fromPage(app).post("/api/auth/logout")],
  ["log out everywhere", () => fromPage(app).post("/api/auth/logout-all")],
  ["the notes", () => fromPage(app).post("/api/journal").send({ filters: {} })],
  ["the body parts", () => fromPage(app).get("/api/journal/body-parts")],
  ["the timeline", () => fromPage(app).get("/api/journal/timeline")],
  ["the summary", () => fromPage(app).get("/api/journal/summary")],
  ["the highlights", () => fromPage(app).post("/api/journal/summary/highlights").send({ body_part: "knee" })],
  ["one note", () => fromPage(app).get("/api/notes/5")],
  ["saving a note", () => fromPage(app).post("/api/notes").send({ text: "knee sore" })],
  ["fixing a note", () => fromPage(app).put("/api/notes/5/fields").send({ body_part: null, severity: null, note_date: null })],
  ["deleting a note", () => fromPage(app).delete("/api/notes/5")],
  ["the documents", () => fromPage(app).get("/api/documents")],
  ["fixing a document", () => fromPage(app).put("/api/documents/3/fields").send(FIELDS)],
  ["a document's file", () => fromPage(app).get("/api/documents/3/file")],
  ["deleting a document", () => fromPage(app).delete("/api/documents/3")],
  ["an upload", () => fromPage(app).post("/api/documents").attach("file", Buffer.from("%PDF-1.4"), "a.pdf")],
  ["the facts", () => fromPage(app).get("/api/facts")],
  ["deleting a fact", () => fromPage(app).delete("/api/facts/4")],
  ["a question", () => fromPage(app).post("/api/agent/stream").send({ conversation_id: CHAT, question: "How is my knee?" })],
  ["Confirm", () => fromPage(app).post("/api/agent/confirm").send({ conversation_id: CHAT, key: KEY, decision: "confirm" })],
];

describe.each(ROUTES)("The session on %s", (_name, call) => {
  it("goes to Python from the cookie, and an ended one is a 401 with its code", async () => {
    pythonAnswers(401, { detail: { code: "no_session", message: MESSAGE } });
    const response = await call().set("Cookie", "theme=dark; session=abc_DEF-123").set("X-Session-Id", "from-the-browser");
    expect(sent).toEqual(["abc_DEF-123"]);
    expect(response.status).toBe(401);
    expect(response.body).toEqual({ error: MESSAGE, code: "no_session" });
    expect(response.headers["cache-control"]).toBe("no-store");
  });
});

describe("The session cookie", () => {
  it.each([
    ["no cookie", ""],
    ["another cookie", "my_session=abc"],
    ["an empty one", "session="],
    ["characters no session id has", "session=a b"],
    ["one that is too long", `session=${"a".repeat(201)}`],
  ])("sends no session for %s, and never the browser's own header", async (_name, cookie) => {
    pythonAnswers(200, []);
    await fromPage(app).get("/api/journal/body-parts").set("Cookie", cookie).set("X-Session-Id", "from-the-browser");
    expect(sent).toEqual([null]);
  });

  it("is never mixed up between two requests at the same time", async () => {
    pythonAnswers(200, []);
    const ids = Array.from({ length: 20 }, (_, n) => `user-${n}`);
    await Promise.all(ids.map((id) => fromPage(app).post("/api/journal").set("Cookie", `session=${id}`).send({ filters: {} })));
    expect([...sent].sort()).toEqual([...ids].sort());
  });

  it("another 401 from Python does not say the browser is logged out", async () => {
    pythonAnswers(401, { detail: "secret" });
    const response = await fromPage(app).get("/api/facts");
    expect(response.status).toBe(502);
    expect(JSON.stringify(response.body)).not.toContain("secret");
  });
});

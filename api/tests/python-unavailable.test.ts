import type request from "supertest";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { agentClient } from "../src/agent/python-client.js";
import { askNotesClient } from "../src/ask-notes/python-client.js";
import { createApp } from "../src/app.js";
import { documentsClient } from "../src/documents/python-client.js";
import { journalClient } from "../src/journal/python-client.js";
import { fromPage } from "./from-page.js";

// The real clients and routes, with a fake Python behind fetch.
const app = createApp({ journal: journalClient, askNotes: askNotesClient, agent: agentClient, documents: documentsClient });
const DOWN = "The journal is unavailable. Is the database running? Try again.";
const FIELDS = { doc_date: null, doctor: null, clinic: null, diagnosis: null, medications: null, follow_ups: null, body_part: null, doc_type: null };

function pythonAnswers(status: number, body: unknown): void {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(typeof body === "string" ? body : JSON.stringify(body), { status })));
}

beforeEach(() => void vi.spyOn(console, "error").mockImplementation(() => undefined));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const ROUTES: [string, () => request.Test][] = [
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
];

describe.each(ROUTES)("When Python fails on %s", (_name, call) => {
  it("passes a 503 on with its message", async () => {
    pythonAnswers(503, { detail: DOWN });
    const response = await call();
    expect(response.status).toBe(503);
    expect(response.body).toEqual({ error: DOWN });
  });

  it.each([
    [500, { detail: "secret" }],
    [503, "not JSON"],
    [503, { detail: [{ msg: "secret" }] }],
  ])("answers 502 with its own text for %i %j", async (status, body) => {
    pythonAnswers(status, body);
    const response = await call();
    expect(response.status).toBe(502);
    expect(JSON.stringify(response.body)).not.toContain("secret");
  });
});

describe("When Python fails before the answer stream starts", () => {
  const ask = () => fromPage(app).post("/api/agent/stream")
    .send({ conversation_id: "11111111-1111-4111-8111-111111111111", question: "How is my knee?" });

  it.each([
    [503, { detail: DOWN }, DOWN],
    [500, { detail: "secret" }, "Connection to the AI service was lost."],
  ])("sends an error event for a %i", async (status, body, message) => {
    pythonAnswers(status, body);
    const response = await ask();
    expect(response.status).toBe(200);
    expect(response.text).toBe(`data: ${JSON.stringify({ type: "error", message })}\n\n`);
  });
});

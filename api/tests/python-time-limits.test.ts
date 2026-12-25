import type { Express } from "express";
import { createServer, type RequestListener, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import type request from "supertest";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import {
  DOCUMENT_UPLOAD_TIMEOUT_MS,
  HIGHLIGHTS_TIMEOUT_MS,
  JOURNAL_SEARCH_TIMEOUT_MS,
  READ_TIMEOUT_MS,
  SAVE_TIMEOUT_MS,
} from "../src/config.js";
import { fromPage } from "./from-page.js";

// The real clients and routes, against a fake Python service that takes the call and never answers.
const never: RequestListener = () => undefined;
let answer = never;
let python: Server;
let app: Express;
let limits: number[]; // the limit each call to Python asked for

beforeAll(async () => {
  python = createServer((req, res) => answer(req, res)).listen(0, "127.0.0.1");
  await new Promise((resolve) => python.once("listening", resolve));
  vi.stubEnv("PYTHON_URL", `http://127.0.0.1:${(python.address() as AddressInfo).port}`); // read when the clients are loaded
  vi.resetModules();
  const [{ createApp }, { journalClient }, { askNotesClient }, { agentClient }, { documentsClient }] = await Promise.all([
    import("../src/app.js"),
    import("../src/journal/python-client.js"),
    import("../src/ask-notes/python-client.js"),
    import("../src/agent/python-client.js"),
    import("../src/documents/python-client.js"),
  ]);
  app = createApp({ journal: journalClient, askNotes: askNotesClient, agent: agentClient, documents: documentsClient });
});

afterAll(() => {
  vi.unstubAllEnvs();
  python.closeAllConnections();
  python.close();
});

beforeEach(() => {
  answer = never;
  limits = [];
  const real = AbortSignal.timeout.bind(AbortSignal);
  vi.spyOn(AbortSignal, "timeout").mockImplementation((ms) => {
    limits.push(ms);
    return real(50); // a short limit, so the test runs fast
  });
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => void vi.restoreAllMocks());

const TOO_SLOW = "The AI service took too long to answer. Try again. If it happens again, restart the AI service.";
const SAVE = "Saving this note took too long. It may still finish. You can try again: the same note is not saved twice.";
const CONFIRM = "This may still have been saved. Check your journal before you try again.";
const HIGHLIGHTS = "The highlights could not be made right now. Try again.";
const UPLOAD = "Reading this PDF took too long. It may still finish: check your documents, then try again.";
const FIELDS = { doc_date: null, doctor: null, clinic: null, diagnosis: null, medications: null, follow_ups: null, body_part: null, doc_type: null };
const KEYS = { conversation_id: "11111111-1111-4111-8111-111111111111", key: "22222222-2222-4222-8222-222222222222" };

const CALLS: [string, number, string, () => request.Test][] = [
  ["the notes, no text typed", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).post("/api/journal").send({ filters: {} })],
  ["the notes, only spaces typed", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).post("/api/journal").send({ query: "   ", filters: {} })],
  ["the notes, by text", JOURNAL_SEARCH_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).post("/api/journal").send({ query: "knee", filters: {} })],
  ["the body parts", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).get("/api/journal/body-parts")],
  ["the timeline", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).get("/api/journal/timeline")],
  ["the summary", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).get("/api/journal/summary")],
  ["the highlights", HIGHLIGHTS_TIMEOUT_MS, HIGHLIGHTS, () => fromPage(app).post("/api/journal/summary/highlights").send({ body_part: "knee" })],
  ["one note", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).get("/api/notes/5")],
  ["saving a note", SAVE_TIMEOUT_MS, SAVE, () => fromPage(app).post("/api/notes").send({ text: "knee sore" })],
  ["fixing a note", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).put("/api/notes/5/fields").send({ body_part: null, severity: null, note_date: null })],
  ["deleting a note", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).delete("/api/notes/5")],
  ["the documents", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).get("/api/documents")],
  ["fixing a document", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).put("/api/documents/3/fields").send(FIELDS)],
  ["a document's file", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).get("/api/documents/3/file")],
  ["deleting a document", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).delete("/api/documents/3")],
  ["an upload", DOCUMENT_UPLOAD_TIMEOUT_MS, UPLOAD, () => fromPage(app).post("/api/documents").attach("file", Buffer.from("%PDF-1.4"), "a.pdf")],
  ["the facts", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).get("/api/facts")],
  ["deleting a fact", READ_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).delete("/api/facts/4")],
  ["Confirm", SAVE_TIMEOUT_MS, CONFIRM, () => fromPage(app).post("/api/agent/confirm").send({ ...KEYS, decision: "confirm" })],
  ["Cancel", SAVE_TIMEOUT_MS, TOO_SLOW, () => fromPage(app).post("/api/agent/confirm").send({ ...KEYS, decision: "cancel" })],
];

describe("When Python never answers", () => {
  it.each(CALLS)("%s stops at its own limit with a JSON 504", async (_name, limit, message, call) => {
    const response = await call();
    expect(limits).toEqual([limit]);
    expect(response.status).toBe(504);
    expect(response.body).toEqual({ error: message });
  });

  it("stops too when Python starts an answer and never ends it", async () => {
    answer = (_req, res) => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.write("[");
    };
    const response = await fromPage(app).get("/api/journal/body-parts");
    expect(response.status).toBe(504);
    expect(response.body).toEqual({ error: TOO_SLOW });
  });

  const FAILED: [string, number, string, () => request.Test][] = [
    ["a 503", 503, TOO_SLOW, () => fromPage(app).get("/api/journal/body-parts")],
    ["a refused document field", 422, TOO_SLOW, () => fromPage(app).put("/api/documents/3/fields").send(FIELDS)],
    ["a missing document file", 404, TOO_SLOW, () => fromPage(app).get("/api/documents/3/file")],
    ["a refused upload", 422, UPLOAD, () => fromPage(app).post("/api/documents").attach("file", Buffer.from("%PDF-1.4"), "a.pdf")],
  ];

  it.each(FAILED)("stops too when %s never ends", async (_name, status, message, call) => {
    answer = (req, res) => {
      req.resume();
      res.writeHead(status, { "Content-Type": "application/json" });
      res.write("{");
    };
    const response = await call();
    expect(response.status).toBe(504);
    expect(response.body).toEqual({ error: message });
  });
});

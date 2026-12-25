import request from "supertest";
import { afterEach, expect, it, vi } from "vitest";
import { agentClient } from "../src/agent/python-client.js";
import { createApp } from "../src/app.js";
import { documentsClient } from "../src/documents/python-client.js";
import { journalClient } from "../src/journal/python-client.js";
import { fromPage } from "./from-page.js";

const app = createApp({ agent: agentClient, documents: documentsClient, journal: journalClient });
const CHAT = "11111111-1111-4111-8111-111111111111";
const python = (body: BodyInit, status = 200) => vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { status })));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it.each([
  ["an answer", 200, () => { python("[]"); return fromPage(app).get("/api/journal/body-parts"); }],
  ["a PDF", 200, () => { python("%PDF-1.4"); return fromPage(app).get("/api/documents/3/file"); }],
  ["the answer stream", 200, () => { python('data: {"type":"error","message":"x"}\n\n'); return fromPage(app).post("/api/agent/stream").send({ conversation_id: CHAT, question: "How is my knee?" }); }],
  ["a failure", 502, () => { python("boom", 500); return fromPage(app).get("/api/journal/body-parts"); }],
  ["a refused website", 403, () => request(app).get("/api/journal/body-parts").set("Origin", "https://evil.example")],
  ["broken JSON", 400, () => fromPage(app).post("/api/journal").set("Content-Type", "application/json").send("{")],
  ["an unknown path", 404, () => fromPage(app).get("/api/nothing")],
])("%s is never kept by the browser, and allows no other website", async (_name, status, call) => {
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  const response = await call();
  expect(response.status).toBe(status);
  expect(response.headers).toMatchObject({ "cache-control": "no-store", "x-content-type-options": "nosniff", "referrer-policy": "no-referrer" });
  expect(Object.keys(response.headers).filter((name) => name.startsWith("access-control-"))).toEqual([]);
});

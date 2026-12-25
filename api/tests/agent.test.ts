import { describe, expect, it, vi } from "vitest";
import { createApp } from "../src/app.js";
import { agentClient, type AgentClient } from "../src/agent/python-client.js";
import type { AgentRequest, ConfirmRequest } from "../src/agent/schemas.js";
import { fromPage } from "./from-page.js";

const CONVERSATION = "3f1c2b8a-5d4e-4f6a-9b7c-1a2b3c4d5e6f";
const KEY = "60c6caa4-85ba-4bcb-aa06-e2e1765b67d7";

const STEPS = [
  { type: "model_call", n: 1, seconds: 3.4, tools: ["calculator"] },
  { type: "tool", tool: "calculator", arguments: { a: 17, op: "*", b: 4 }, result: "68", status: "ran", seconds: 0.002 },
  { type: "model_call", n: 2, seconds: 0.7, tools: [] },
  { type: "check", round: 1, problems: [] },
  { type: "done", answer: "17 times 4 is 68.", stop_reason: "answered", model_calls: 2, seconds: 4.1, pending: null, citations: [] },
];

type Fake = AgentClient & { asked: AgentRequest[]; confirmed: ConfirmRequest[] };

function fakePython(events: unknown[], confirmAnswer = { status: 200, body: {} as unknown }): Fake {
  const asked: AgentRequest[] = [];
  const confirmed: ConfirmRequest[] = [];
  return {
    asked,
    confirmed,
    async *stream(agentRequest) {
      asked.push(agentRequest);
      yield* events;
    },
    async confirm(confirmRequest) {
      confirmed.push(confirmRequest);
      return confirmAnswer;
    },
    async facts() {
      return { facts: [{ id: 4, text: "I am left-handed." }] };
    },
    async forgetFact(id) {
      return id === 4;
    },
  };
}

const app = (python: AgentClient) => createApp({ agent: python });

function eventsIn(text: string): unknown[] {
  return text
    .split("\n")
    .filter((line) => line.startsWith("data: "))
    .map((line) => JSON.parse(line.slice("data: ".length)));
}

describe("Agent API", () => {
  it("streams each step of the trace to the browser", async () => {
    const python = fakePython(STEPS);
    const response = await fromPage(app(python))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: " What is 17 times 4? " });
    expect(response.status).toBe(200);
    expect(response.headers["content-type"]).toContain("text/event-stream");
    expect(eventsIn(response.text)).toEqual(STEPS);
    expect(python.asked).toEqual([{ conversation_id: CONVERSATION, question: "What is 17 times 4?" }]);
  });

  it("passes the emergency warning and level through, and rejects an unknown level", async () => {
    const warning = { level: "medical", message: "This could be a medical emergency." };
    const events = [{ type: "emergency", ...warning }, { ...STEPS[4], emergency: warning }];
    const good = await fromPage(app(fakePython(events)))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "Chest pain since yesterday" });
    expect(eventsIn(good.text)).toEqual(events);

    const bad = await fromPage(app(fakePython([{ type: "emergency", level: "mild", message: "?" }])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "Chest pain since yesterday" });
    expect(eventsIn(bad.text)).toEqual([{ type: "error", message: "The AI service sent something unexpected." }]);
  });

  it("passes the answer's citations through, and rejects a broken one", async () => {
    const citation = { note_id: 70, chunk_id: 7, start: 10, end: 40, quote: "no X-ray was needed" };
    const done = { ...STEPS[4], citations: [citation] };
    const good = await fromPage(app(fakePython([done])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "X-ray?" });
    expect(eventsIn(good.text)).toEqual([done]);

    const broken = { ...STEPS[4], citations: [{ ...citation, quote: undefined }] };
    const bad = await fromPage(app(fakePython([broken])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "X-ray?" });
    expect(eventsIn(bad.text)).toEqual([{ type: "error", message: "The AI service sent something unexpected." }]);
  });

  it("passes a proposed write through with its key", async () => {
    const done = {
      type: "done",
      answer: 'I can save this note:\n"Knee sore."\nNothing is saved until you confirm.',
      stop_reason: "needs_confirmation",
      model_calls: 1,
      seconds: 0.6,
      pending: {
        key: KEY,
        tool: "addNote",
        arguments: { text: "Knee sore." },
        card: { title: "Save this note?", text: "Knee sore.", action: "Save note" },
      },
      citations: [],
    };
    const response = await fromPage(app(fakePython([STEPS[0], done])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "Save: knee sore" });
    expect(eventsIn(response.text)).toEqual([STEPS[0], done]);
  });

  it("rejects a proposed write without its confirm card", async () => {
    const done = {
      type: "done",
      answer: "I can save this note.",
      stop_reason: "needs_confirmation",
      model_calls: 1,
      seconds: 0.6,
      pending: { key: KEY, tool: "addNote", arguments: { text: "Knee sore." } },
      citations: [],
    };
    const response = await fromPage(app(fakePython([done])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "Save: knee sore" });
    expect(eventsIn(response.text)).toEqual([{ type: "error", message: "The AI service sent something unexpected." }]);
  });

  it("passes the answer's text through as it is written, and a reset (Project 4.1)", async () => {
    const events = [
      { type: "text", text: "Let me " },
      { type: "reset" },
      { type: "text", text: "17 times 4 " },
      { type: "text", text: "is 68." },
      STEPS[4],
    ];
    const response = await fromPage(app(fakePython(events)))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "What is 17 times 4?" });
    expect(eventsIn(response.text)).toEqual(events);

    const bad = await fromPage(app(fakePython([{ type: "text" }])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "What is 17 times 4?" });
    expect(eventsIn(bad.text)).toEqual([{ type: "error", message: "The AI service sent something unexpected." }]);
  });

  it("passes what a search found through without any other field, and rejects a note with no id", async () => {
    const note = { kind: "note", note_id: 3, date: "2026-03-05", body_part: "knee" };
    const pdf = { kind: "pdf", document_id: 9, page: 3, title: "Knee MRI", date: null };
    const response = await fromPage(app(fakePython([{ type: "found", items: [{ ...note, text: "secret" }, pdf] }, STEPS[4]])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "knee" });
    expect(eventsIn(response.text)).toEqual([{ type: "found", items: [note, pdf] }, STEPS[4]]);

    const bad = await fromPage(app(fakePython([{ type: "found", items: [{ kind: "note", date: null, body_part: null }] }])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "knee" });
    expect(eventsIn(bad.text)).toEqual([{ type: "error", message: "The AI service sent something unexpected." }]);
  });

  it("passes a failed check and the fixed answer through", async () => {
    const check = { type: "check", round: 3, problems: ["These numbers are not in any tool result: 7."] };
    const done = {
      type: "done",
      answer: "I couldn't give an answer that passed my checks, so I won't guess.",
      stop_reason: "failed_check",
      model_calls: 3,
      seconds: 2.1,
      pending: null,
      citations: [],
    };
    const response = await fromPage(app(fakePython([check, done])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "How bad was my knee?" });
    expect(eventsIn(response.text)).toEqual([check, done]);
  });

  it("rejects a check event without its problems list", async () => {
    const response = await fromPage(app(fakePython([{ type: "check", round: 1 }])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "knee" });
    expect(eventsIn(response.text)).toEqual([{ type: "error", message: "The AI service sent something unexpected." }]);
  });

  it("passes the router's route through, and rejects an unknown route (step 14)", async () => {
    const route = { type: "route", route: "searchNotes", reason: "searchNotes 0.91", seconds: 0.02 };
    const done = { type: "done", answer: "Found 1 notes", stop_reason: "answered", model_calls: 0, seconds: 0.2, pending: null, citations: [] };
    const response = await fromPage(app(fakePython([route, done])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "Show my knee notes" });
    expect(eventsIn(response.text)).toEqual([route, done]);

    const bad = await fromPage(app(fakePython([{ ...route, route: "addNote" }])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "Show my knee notes" });
    expect(eventsIn(bad.text)).toEqual([{ type: "error", message: "The AI service sent something unexpected." }]);
  });

  it("rejects bad questions with 400 and never calls Python", async () => {
    const python = fakePython(STEPS);
    for (const body of [
      { conversation_id: CONVERSATION, question: "  " },
      { conversation_id: CONVERSATION, question: "knee\u0000" },
      { conversation_id: CONVERSATION, question: "x".repeat(2001) },
      { conversation_id: "not-an-id", question: "knee" },
      { question: "knee" },
    ]) {
      expect((await fromPage(app(python)).post("/api/agent/stream").send(body)).status).toBe(400);
    }
    expect(python.asked).toEqual([]);
  });

  it("stops with an error event when Python sends something unexpected", async () => {
    const response = await fromPage(app(fakePython([{ type: "tool", tool: "calculator" }, STEPS[4]])))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "knee" });
    expect(eventsIn(response.text)).toEqual([{ type: "error", message: "The AI service sent something unexpected." }]);
  });

  it("sends 'connection lost' when the Python stream drops", async () => {
    const python = fakePython([]);
    python.stream = async function* () {
      yield STEPS[0];
      throw new Error("socket hang up");
    };
    const response = await fromPage(app(python))
      .post("/api/agent/stream")
      .send({ conversation_id: CONVERSATION, question: "knee" });
    expect(eventsIn(response.text)).toEqual([
      STEPS[0],
      { type: "error", message: "Connection to the AI service was lost." },
    ]);
  });

  it("confirms with the key only: extra fields never reach Python", async () => {
    const python = fakePython([], { status: 200, body: { message: "Saved your note.", outcome: "ran" } });
    const response = await fromPage(app(python))
      .post("/api/agent/confirm")
      .send({ conversation_id: CONVERSATION, key: KEY, decision: "confirm", arguments: { text: "evil" } });
    expect(response.status).toBe(200);
    expect(response.body).toEqual({ message: "Saved your note.", outcome: "ran" });
    expect(python.confirmed).toEqual([{ conversation_id: CONVERSATION, key: KEY, decision: "confirm" }]);
  });

  it("passes a run query's plain answer and its details through", async () => {
    const body = { message: "4 notes about knee.", outcome: "ran", details: "SQL: SELECT count(*) FROM journal\n1 row:" };
    const response = await fromPage(app(fakePython([], { status: 200, body })))
      .post("/api/agent/confirm")
      .send({ conversation_id: CONVERSATION, key: KEY, decision: "confirm" });
    expect(response.status).toBe(200);
    expect(response.body).toEqual(body);
  });

  it("passes Python's 404 and 503 on with their message", async () => {
    for (const [status, detail] of [
      [404, "No pending save with this key. Ask again."],
      [503, "Saving failed (ConnectionError). Try again: it can't save twice."],
    ] as const) {
      const response = await fromPage(app(fakePython([], { status, body: { detail } })))
        .post("/api/agent/confirm")
        .send({ conversation_id: CONVERSATION, key: KEY, decision: "confirm" });
      expect(response.status).toBe(status);
      expect(response.body).toEqual({ error: detail });
    }
  });

  it("rejects a bad confirmation with 400 and answers 502 for anything unexpected", async () => {
    const python = fakePython([], { status: 200, body: { outcome: "hacked" } });
    const bad = await fromPage(app(python)).post("/api/agent/confirm").send({ conversation_id: CONVERSATION, key: KEY, decision: "maybe" });
    expect(bad.status).toBe(400);
    expect(python.confirmed).toEqual([]);
    const odd = await fromPage(app(python)).post("/api/agent/confirm").send({ conversation_id: CONVERSATION, key: KEY, decision: "cancel" });
    expect(odd.status).toBe(502);
  });

  it("answers 502 when Python is down", async () => {
    const python = fakePython([]);
    python.confirm = async () => {
      throw new Error("ECONNREFUSED");
    };
    const response = await fromPage(app(python))
      .post("/api/agent/confirm")
      .send({ conversation_id: CONVERSATION, key: KEY, decision: "confirm" });
    expect(response.status).toBe(502);
    expect(response.body).toEqual({ error: "The AI service is not available." });
  });
});

describe("Facts API", () => {
  it("lists the facts", async () => {
    const response = await fromPage(app(fakePython([]))).get("/api/facts");
    expect(response.status).toBe(200);
    expect(response.body).toEqual({ facts: [{ id: 4, text: "I am left-handed." }] });
  });

  it("answers 502 when Python's list has another shape", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ facts: [{ id: "4" }] }), { status: 200 })));
    expect((await fromPage(app(agentClient)).get("/api/facts")).status).toBe(502);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("deletes a fact with 204, 404 for an unknown one, 400 for a bad id", async () => {
    const python = fakePython([]);
    expect((await fromPage(app(python)).delete("/api/facts/4")).status).toBe(204);
    const unknown = await fromPage(app(python)).delete("/api/facts/5");
    expect(unknown.status).toBe(404);
    expect(unknown.body).toEqual({ error: "Fact not found." });
    expect((await fromPage(app(python)).delete("/api/facts/0")).status).toBe(400);
  });
});

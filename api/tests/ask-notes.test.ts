import { describe, expect, it } from "vitest";
import { createApp } from "../src/app.js";
import { readEvents, type AskNotesClient } from "../src/ask-notes/python-client.js";
import type { NoteFieldsRequest, NoteRequest } from "../src/ask-notes/schemas.js";
import { fromPage } from "./from-page.js";

const NOTE = { id: 5, text: "Saw Dr. Lambert.", body_part: "ankle", severity: 4, note_date: "2026-04-06" };

type Fake = AskNotesClient & { saved: NoteRequest[]; fixed: [number, NoteFieldsRequest][] };

function fakePython(): Fake {
  const saved: NoteRequest[] = [];
  const fixed: [number, NoteFieldsRequest][] = [];
  return {
    saved,
    fixed,
    async note(id) {
      return id === 5 ? NOTE : null;
    },
    async save(noteRequest) {
      saved.push(noteRequest);
      return { note_id: 5, chunks: 1, created: true };
    },
    async fixFields(id, fields) {
      fixed.push([id, fields]);
      return id === 5 ? { ...NOTE, ...fields } : null;
    },
    async remove(id) {
      return id === 5;
    },
  };
}

const FIXED = { body_part: "knee", severity: 3, note_date: "2026-04-03" };

function app(python: AskNotesClient) {
  return createApp({ askNotes: python });
}

describe("Notes API", () => {
  it("returns one note, 404 for an unknown one, 400 for a bad id", async () => {
    const python = fakePython();
    expect((await fromPage(app(python)).get("/api/notes/5")).body).toEqual(NOTE);
    expect((await fromPage(app(python)).get("/api/notes/6")).status).toBe(404);
    expect((await fromPage(app(python)).get("/api/notes/abc")).status).toBe(400);
  });

  it("deletes a note with 204, 404 for an unknown one, 400 for a bad id", async () => {
    const python = fakePython();
    expect((await fromPage(app(python)).delete("/api/notes/5")).status).toBe(204);
    const unknown = await fromPage(app(python)).delete("/api/notes/6");
    expect(unknown.status).toBe(404);
    expect(unknown.body).toEqual({ error: "Note not found." });
    expect((await fromPage(app(python)).delete("/api/notes/abc")).status).toBe(400);
  });

  it("saves a note exactly as typed", async () => {
    const python = fakePython();
    const response = await fromPage(app(python)).post("/api/notes").send({ text: " Knee sore after the run. " });
    expect(response.body).toEqual({ note_id: 5, chunks: 1, created: true });
    expect(python.saved).toEqual([{ text: " Knee sore after the run. " }]);
  });

  it.each([{}, { text: "" }, { text: "   " }, { text: "\u0085" }, { text: "knee\u0000" }, { text: "x".repeat(20_001) }, { text: "ok", user_id: "x" }])(
    "rejects the note %j with 400 and never calls Python",
    async (body) => {
      const python = fakePython();
      expect((await fromPage(app(python)).post("/api/notes").send(body)).status).toBe(400);
      expect(python.saved).toEqual([]);
    },
  );

  it("corrects a note's fields, and null clears one", async () => {
    const python = fakePython();
    const response = await fromPage(app(python)).put("/api/notes/5/fields").send(FIXED);
    expect(response.body).toEqual({ ...NOTE, ...FIXED });
    const cleared = { body_part: null, severity: null, note_date: null };
    await fromPage(app(python)).put("/api/notes/5/fields").send(cleared);
    expect(python.fixed).toEqual([[5, FIXED], [5, cleared]]);
  });

  it("returns 404 for a note that isn't yours", async () => {
    expect((await fromPage(app(fakePython())).put("/api/notes/6/fields").send(FIXED)).status).toBe(404);
  });

  it.each([
    ["abc", FIXED],
    ["5", { ...FIXED, severity: 11 }],
    ["5", { ...FIXED, severity: 2.5 }],
    ["5", { ...FIXED, note_date: "2026-02-30" }],
    ["5", { ...FIXED, body_part: "x".repeat(101) }],
    ["5", { ...FIXED, body_part: "knee\u0000" }],
    ["5", { body_part: "knee" }], // all three fields are sent
    ["5", { ...FIXED, injury: "sprain" }],
  ])("rejects note %s with %j with 400 and never calls Python", async (id, body) => {
    const python = fakePython();
    expect((await fromPage(app(python)).put(`/api/notes/${id}/fields`).send(body)).status).toBe(400);
    expect(python.fixed).toEqual([]);
  });

  it("reads Server-Sent Events even when they arrive cut into pieces", async () => {
    const text = 'data: {"type":"reset"}\n\ndata: {"type":"answer","text":"hi"}\n\n';
    const bytes = new TextEncoder().encode(text);
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        for (let i = 0; i < bytes.length; i += 7) controller.enqueue(bytes.slice(i, i + 7));
        controller.close();
      },
    });
    const events: unknown[] = [];
    for await (const event of readEvents(body)) events.push(event);
    expect(events).toEqual([{ type: "reset" }, { type: "answer", text: "hi" }]);
  });
});

import { READ_TIMEOUT_MS, SAVE_TIMEOUT_MS } from "../config.js";
import { deleteInPython } from "../delete-route.js";
import { failed } from "../python-errors.js";
import { IngestResult, Note, type NoteFieldsRequest, type NoteRequest } from "./schemas.js";

const PYTHON_URL = process.env.PYTHON_URL ?? "http://localhost:8000";

// Project 2: the calls the API makes to the Python service. An interface, so tests can pass a fake.
export interface AskNotesClient {
  // One full note, or null if it doesn't exist.
  note(id: number): Promise<Note | null>;
  // Project 4.1, New entry: save a note (the model extracts its fields), and correct those fields.
  save(request: NoteRequest): Promise<IngestResult>;
  fixFields(id: number, fields: NoteFieldsRequest): Promise<Note | null>; // null: not this user's note
  remove(id: number): Promise<boolean>; // false: not this user's note
}

// Server-Sent Events: each event is "data: {json}" followed by an empty line. Used by the agent.
export async function* readEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<unknown> {
  const decoder = new TextDecoder();
  let buffer = "";
  for await (const bytes of body) {
    buffer += decoder.decode(bytes, { stream: true });
    let end = buffer.indexOf("\n\n");
    while (end !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      for (const line of block.split("\n")) {
        if (line.startsWith("data: ")) yield JSON.parse(line.slice("data: ".length));
      }
      end = buffer.indexOf("\n\n");
    }
  }
}

export const askNotesClient: AskNotesClient = {
  async note(id) {
    const response = await fetch(`${PYTHON_URL}/notes/${id}`, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) });
    if (response.status === 404) return null;
    if (!response.ok) return failed(response, `/notes/${id}`);
    return Note.parse(await response.json()); // check Python's answer too
  },
  async save(request) {
    const response = await fetch(`${PYTHON_URL}/notes`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
      signal: AbortSignal.timeout(SAVE_TIMEOUT_MS),
    });
    if (!response.ok) return failed(response, "/notes");
    return IngestResult.parse(await response.json());
  },
  async fixFields(id, fields) {
    const response = await fetch(`${PYTHON_URL}/notes/${id}/fields`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
      signal: AbortSignal.timeout(READ_TIMEOUT_MS),
    });
    if (response.status === 404) return null;
    if (!response.ok) return failed(response, `/notes/${id}/fields`);
    return Note.parse(await response.json());
  },
  remove: (id) => deleteInPython(PYTHON_URL, `/notes/${id}`),
};

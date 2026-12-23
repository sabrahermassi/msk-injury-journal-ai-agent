import { READ_TIMEOUT_MS, SAVE_TIMEOUT_MS } from "../config.js";
import { deleteInPython } from "../delete-route.js";
import { failed } from "../python-errors.js";
import { readEvents } from "../ask-notes/python-client.js";
import { FactList, type AgentRequest, type ConfirmRequest } from "./schemas.js";

const PYTHON_URL = process.env.PYTHON_URL ?? "http://localhost:8000";

// Project 4: the calls the API makes to the Python agent. An interface, so tests can pass a fake.
export interface AgentClient {
  // The trace events, as Python sends them (checked by the route).
  stream(request: AgentRequest, signal: AbortSignal): AsyncIterable<unknown>;
  // Python's status and JSON body: the route checks both.
  confirm(request: ConfirmRequest): Promise<{ status: number; body: unknown }>;
  facts(): Promise<FactList>;
  forgetFact(id: number): Promise<boolean>; // false: not this user's fact
}

export const agentClient: AgentClient = {
  async *stream(request, signal) {
    const response = await fetch(`${PYTHON_URL}/agent/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
      signal,
    });
    if (!response.ok || response.body === null) {
      throw new Error(`Python service answered ${response.status} on /agent/stream`);
    }
    yield* readEvents(response.body);
  },
  async confirm(request) {
    const response = await fetch(`${PYTHON_URL}/agent/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
      signal: AbortSignal.timeout(SAVE_TIMEOUT_MS),
    });
    return { status: response.status, body: await response.json() };
  },
  async facts() {
    const response = await fetch(`${PYTHON_URL}/facts`, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) });
    if (!response.ok) return failed(response, "/facts");
    return FactList.parse(await response.json());
  },
  forgetFact: (id) => deleteInPython(PYTHON_URL, `/facts/${id}`),
};

import { HIGHLIGHTS_TIMEOUT_MS, JOURNAL_SEARCH_TIMEOUT_MS, READ_TIMEOUT_MS } from "../config.js";
import { failed } from "../python-errors.js";
import {
  BodyParts,
  Highlights,
  JournalNotes,
  Summary,
  Timeline,
  type HighlightsRequest,
  type JournalNote,
  type JournalRequest,
  type SummaryQuery,
  type TimelinePoint,
} from "./schemas.js";

const PYTHON_URL = process.env.PYTHON_URL ?? "http://localhost:8000";

// Project 4.1: the journal pages' calls to the Python service. An interface, so tests can pass a fake.
export interface JournalClient {
  notes(request: JournalRequest): Promise<JournalNote[]>;
  bodyParts(): Promise<string[]>;
  timeline(): Promise<TimelinePoint[]>;
  summary(query: SummaryQuery): Promise<Summary>;
  highlights(request: HighlightsRequest): Promise<Highlights>;
}

async function callPython(path: string, init: RequestInit = {}, timeoutMs = READ_TIMEOUT_MS): Promise<unknown> {
  const response = await fetch(`${PYTHON_URL}${path}`, { ...init, signal: AbortSignal.timeout(timeoutMs) });
  if (!response.ok) return failed(response, path);
  return response.json();
}

export const journalClient: JournalClient = {
  async notes(request) {
    const init = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) };
    // only a typed text is embedded, not spaces
    const body = await callPython("/journal", init, request.query?.trim() ? JOURNAL_SEARCH_TIMEOUT_MS : READ_TIMEOUT_MS);
    return JournalNotes.parse(body); // check Python's answer too
  },
  async bodyParts() {
    return BodyParts.parse(await callPython("/journal/body-parts"));
  },
  async timeline() {
    return Timeline.parse(await callPython("/journal/timeline"));
  },
  async summary(query) {
    const params = new URLSearchParams(Object.entries(query).filter((entry): entry is [string, string] => entry[1] !== undefined));
    return Summary.parse(await callPython(`/journal/summary?${params}`));
  },
  async highlights(request) {
    const init = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) };
    const body = await callPython("/journal/summary/highlights", init, HIGHLIGHTS_TIMEOUT_MS); // up to two model calls
    return Highlights.parse(body);
  },
};

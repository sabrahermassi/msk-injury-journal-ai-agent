// The shapes the TS API sends back, and the calls the Agent page makes.

import { callApi } from "../call-api";
import { failure } from "../server-message";

// empty: the reply had no text and no tool call, and what happened next
export type ModelCallEvent = {
  type: "model_call";
  n: number;
  seconds: number;
  tools: string[];
  empty?: "asked_again" | "ran_notes" | "stopped";
};

export type ToolEvent = {
  type: "tool";
  tool: string;
  arguments: Record<string, unknown>;
  result: string;
  status: "ran" | "repeated" | "timed_out" | "error";
  seconds: number;
};

// Where the hybrid router sent the question, and why (a rule, or the closest example's score).
// code: answered by code before the router (a question about the agent, a statement, letters that are no words)
export type RouteEvent = {
  type: "route";
  route: "searchNotes" | "askNotes" | "agent" | "code";
  reason: string;
  seconds: number;
};

// Project 4.1: the answer as the model writes it, not checked yet. reset: that text was not the answer.
type TextEvent = { type: "text"; text: string };
type ResetEvent = { type: "reset" };

// The emergency check. crisis: the answer is the crisis message, nothing else ran.
// medical: a warning shown above the answer or Confirm card. Its event comes first, before the answer.
export type Emergency = { level: "crisis" | "medical"; message: string };
type EmergencyEvent = { type: "emergency" } & Emergency;

// The validator checked a final answer. No problems = passed.
export type CheckEvent = { type: "check"; round: number; problems: string[] };

// The confirm card: written by our code from the checked arguments, never by the model.
export type ConfirmCard = { title: string; text: string; action: string };

type Pending = { key: string; tool: string; arguments: Record<string, unknown>; card: ConfirmCard };

// A quote askNotes checked word for word: start and end say where it is in the note's text.
// A checked quote. From a note: where it is in the note, so the page can highlight it. From a PDF: the document and the page.
export type NoteCitation = { note_id: number; chunk_id: number; start: number; end: number; quote: string };
export type DocumentCitation = {
  document_id: number;
  chunk_id: number;
  page: number;
  section_title: string | null;
  title: string;
  doc_date: string | null;
  quote: string;
};
export type Citation = NoteCitation | DocumentCitation;

export function isDocumentCitation(citation: Citation): citation is DocumentCitation {
  return "document_id" in citation;
}

type StopReason =
  | "answered"
  | "max_steps"
  | "time_budget"
  | "empty_reply"
  | "needs_confirmation"
  | "needs_clarification"
  | "failed_check";

export type DoneEvent = {
  type: "done";
  answer: string;
  stop_reason: StopReason;
  model_calls: number;
  seconds: number;
  pending: Pending | null;
  citations: Citation[]; // empty unless the run answered
  emergency?: Emergency | null;
};

// What a search found, sent before the answer is written: never note text.
export type Found =
  | { kind: "note"; note_id: number; date: string | null; body_part: string | null }
  | { kind: "pdf"; document_id: number; page: number; title: string; date: string | null };
export type FoundEvent = { type: "found"; items: Found[] };

export type TraceEvent =
  | FoundEvent
  | ModelCallEvent
  | ToolEvent
  | CheckEvent
  | RouteEvent
  | TextEvent
  | ResetEvent
  | EmergencyEvent
  | DoneEvent
  | { type: "error"; message: string };

export type ConfirmResult = {
  message: string;
  outcome: "ran" | "replayed" | "still_running" | "cancelled" | "left_pending" | "refused";
  details?: string | null; // a query you ran: the SQL and the rows, folded under the message
};

// A fact the user asked the agent to remember.
export type Fact = { id: number; text: string };

export async function fetchFacts(): Promise<Fact[]> {
  const response = await callApi("/api/facts");
  if (!response.ok) throw await failure(response, "Could not load the facts");
  return (await response.json()).facts;
}

// The service's own refusal, word for word: under it the page offers a search.
export const NOT_FOUND = "I could not find that in your notes.";

export const MAX_QUESTION_LENGTH = 2000; // the API rejects longer questions

export class InvalidQuestionError extends Error {}

// Ask the agent and call onEvent for each step as it happens (Server-Sent Events).
export async function streamTrace(
  conversationId: string,
  question: string,
  onEvent: (event: TraceEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const response = await callApi("/api/agent/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ conversation_id: conversationId, question }),
    signal,
  });
  if (response.status === 400) throw new InvalidQuestionError("The question was rejected.");
  if (!response.ok || response.body === null) throw new Error(`Ask failed: ${response.status}`);

  const decoder = new TextDecoder();
  const reader = response.body.getReader();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    let end = buffer.indexOf("\n\n");
    while (end !== -1) {
      const line = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      if (line.startsWith("data: ")) onEvent(JSON.parse(line.slice("data: ".length)));
      end = buffer.indexOf("\n\n");
    }
  }
}

// A Confirm that ran out of time: a note or a fact may still have been saved, so the page must not say it failed.
export class UnsureDecision extends Error {}

// Confirm or Cancel a proposed write. Only the key is sent: the server keeps what will be saved.
export async function decideWrite(
  conversationId: string,
  key: string,
  decision: "confirm" | "cancel",
): Promise<ConfirmResult> {
  const response = await callApi("/api/agent/confirm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ conversation_id: conversationId, key, decision }),
  });
  const body = await response.json().catch(() => ({}));
  if (decision === "confirm" && response.status === 504 && typeof body.error === "string") throw new UnsureDecision(body.error);
  if (!response.ok) throw new Error(body.error ?? "Saving failed. Try again.");
  return body as ConfirmResult;
}

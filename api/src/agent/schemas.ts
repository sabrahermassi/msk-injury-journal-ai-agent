import { z } from "zod";

// What the Agent page sends and what the agent streams back.
const noNul = (text: string) => !text.includes("\u0000");
const id = z.guid(); // any 8-4-4-4-12 hex id, like Python's UUID check

// What React sends to POST /api/agent/stream.
export const AgentRequest = z.object({
  conversation_id: id,
  question: z.string().trim().min(1).max(2000).refine(noNul, "must not contain NUL"),
});
export type AgentRequest = z.infer<typeof AgentRequest>;

// What React sends to POST /api/agent/confirm: only the key, never the write's arguments.
export const ConfirmRequest = z.object({
  conversation_id: id,
  key: id,
  decision: z.enum(["confirm", "cancel"]),
});
export type ConfirmRequest = z.infer<typeof ConfirmRequest>;

export const ConfirmResult = z.object({
  message: z.string(),
  outcome: z.enum(["ran", "replayed", "still_running", "cancelled", "left_pending", "refused"]),
  details: z.string().nullable().optional(), // a query you ran: the SQL and the rows
});
export type ConfirmResult = z.infer<typeof ConfirmResult>;

// The facts the user asked the agent to remember.
export const FactList = z.object({ facts: z.array(z.object({ id: z.number().int().min(1), text: z.string() })) });
export type FactList = z.infer<typeof FactList>;

const seconds = z.number().min(0);
const args = z.record(z.string(), z.unknown());

// A quote askNotes checked word for word. A note citation has note_id and where the quote is in the note, so the page can
// highlight it. A PDF citation has document_id and the page, and no offsets. Never both ids.
const NoteCitation = z.object({
  note_id: z.number().int().min(1),
  chunk_id: z.number().int().min(1),
  start: z.number().int().min(0),
  end: z.number().int().min(0),
  quote: z.string(),
});
const DocumentCitation = z.object({
  document_id: z.number().int().min(1),
  chunk_id: z.number().int().min(1),
  page: z.number().int().min(1),
  section_title: z.string().nullable(),
  title: z.string(),
  doc_date: z.string().nullable(),
  quote: z.string(),
});
const Citation = z.union([NoteCitation, DocumentCitation]);

// The emergency check (plain code in Python). crisis: the answer is the crisis message, nothing else ran.
// medical: a warning the page shows above the answer or Confirm card.
const Emergency = z.object({ level: z.enum(["crisis", "medical"]), message: z.string() });

// One event of the agent's trace. Anything else from Python is rejected.
export const AgentEvent = z.discriminatedUnion("type", [
  z.object({
    type: z.literal("model_call"),
    n: z.number().int().min(1),
    seconds,
    tools: z.array(z.string()),
    // an empty reply: what the loop did next
    empty: z.enum(["asked_again", "ran_notes", "stopped"]).optional(),
  }),
  z.object({
    type: z.literal("tool"),
    tool: z.string(),
    arguments: args,
    result: z.string(),
    status: z.enum(["ran", "repeated", "timed_out", "error"]),
    seconds,
  }),
  // What a search found, sent before the answer is written: ids, dates and titles, never note text.
  z.object({
    type: z.literal("found"),
    items: z.array(
      z.discriminatedUnion("kind", [
        z.object({ kind: z.literal("note"), note_id: z.number().int().min(1), date: z.string().nullable(), body_part: z.string().nullable() }),
        z.object({
          kind: z.literal("pdf"),
          document_id: z.number().int().min(1),
          page: z.number().int().min(1),
          title: z.string(),
          date: z.string().nullable(),
        }),
      ]),
    ),
  }),
  // The hybrid router's choice, before anything else runs.
  z.object({
    type: z.literal("route"),
    route: z.enum(["searchNotes", "askNotes", "agent", "code"]), // code: answered by code, before the router
    reason: z.string(),
    seconds,
  }),
  // A medical emergency word: sent first, so the warning shows before the answer is written.
  z.object({ type: z.literal("emergency"), ...Emergency.shape }),
  // Project 4.1: the answer as the model writes it, not checked yet. reset: that text was not the answer.
  z.object({ type: z.literal("text"), text: z.string() }),
  z.object({ type: z.literal("reset") }),
  // The validator's verdict on a final answer. No problems = passed.
  z.object({ type: z.literal("check"), round: z.number().int().min(1), problems: z.array(z.string()) }),
  z.object({
    type: z.literal("done"),
    answer: z.string(),
    stop_reason: z.enum([
      "answered",
      "max_steps",
      "time_budget",
      "empty_reply",
      "needs_confirmation",
      "needs_clarification",
      "failed_check",
    ]),
    model_calls: z.number().int().min(0),
    seconds,
    pending: z
      .object({
        key: id,
        tool: z.string(),
        arguments: args,
        // Project 4.1: the confirm card, written by Python's code (not the model) from the checked arguments.
        card: z.object({ title: z.string(), text: z.string(), action: z.string() }),
      })
      .nullable(),
    citations: z.array(Citation),
    emergency: Emergency.nullable().optional(),
  }),
  z.object({ type: z.literal("error"), message: z.string() }),
]);
export type AgentEvent = z.infer<typeof AgentEvent>;

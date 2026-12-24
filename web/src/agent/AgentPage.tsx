import { useEffect, useRef, useState, type FormEvent } from "react";
import { fetchNote, NoteNotFound, type Note } from "../ask-notes/api";
import { documentFileUrl, shortDate } from "../documents/api";
import { sentenceCase } from "../journal/words";
import { messageFor } from "../server-message";
import {
  decideWrite,
  InvalidQuestionError,
  MAX_QUESTION_LENGTH,
  streamTrace,
  UnsureDecision,
  type CheckEvent,
  type NoteCitation,
  isDocumentCitation,
  type ConfirmCard,
  type ConfirmResult,
  type DoneEvent,
  type Emergency,
  type ModelCallEvent,
  type RouteEvent,
  type ToolEvent,
  type TraceEvent,
} from "./api";
import Facts from "./Facts";
import ListCard from "../ListCard";
import PageLayout from "../PageLayout";
import RecordCard from "../journal/RecordCard";
import { useRecord } from "../journal/useRecord";
import "./AgentPage.css";

type Step = ModelCallEvent | ToolEvent | CheckEvent | RouteEvent;

// unsure: a Confirm ran out of time, so nobody knows yet if it was saved.
type Outcome = ConfirmResult["outcome"] | "unsure";

type Turn = {
  question: string;
  steps: Step[]; // the live trace, in order
  draft: string; // the answer as it is written, not checked yet: replaced by done.answer
  done: DoneEvent | null;
  emergency: Emergency | null; // the medical warning, shown above the answer as soon as it arrives
  error: string;
  decision: string; // what Confirm or Cancel answered
  details: string; // a query you ran: the SQL and the rows, folded under the answer
  outcome: Outcome | null; // how it ended, for the card's colour and label
  deciding: boolean; // a Confirm or Cancel is on its way: the buttons are disabled
  decided: boolean; // saved, cancelled or left pending: no more buttons
};

const STOP_LABELS: Record<DoneEvent["stop_reason"], string> = {
  answered: "answered",
  needs_confirmation: "waiting for your confirm",
  needs_clarification: "waiting for your answer: type it below",
  max_steps: "stopped: step limit",
  time_budget: "stopped: time limit",
  empty_reply: "stopped: empty reply",
  failed_check: "stopped: the answer failed the checks",
};

// The steps summary once you pressed the button or Cancel.
const DECIDED_LABELS: Record<Outcome, string> = {
  ran: "done after your OK",
  replayed: "done after your OK",
  still_running: "still saving",
  cancelled: "cancelled",
  left_pending: "cancelled, may still save",
  refused: "failed",
  unsure: "may be saved",
};

// A Confirm that ran out of time. The API gets only a key, so its message is the one for a note: the page knows the tool.
// A fact is not shown in the journal, and a query saves nothing, so it simply failed.
const TOO_SLOW: Record<string, { decision: string; outcome: Outcome }> = {
  rememberFact: {
    decision: "This may still have been saved. If you are not sure, ask again: the same fact is not saved twice.",
    outcome: "unsure",
  },
  askDatabase: { decision: "The query took too long. It saves nothing, so you can ask again.", outcome: "refused" },
};

// What the page says while the agent works, from the last step it reported.
const WORKING: Record<string, string> = {
  askNotes: "Reading your notes",
  searchNotes: "Searching your notes",
  askDatabase: "Looking through your journal",
  calculator: "Calculating",
  addNote: "Preparing the note",
  rememberFact: "Preparing the fact",
};

function working(steps: Step[]): string {
  const last = steps[steps.length - 1];
  if (last?.type === "tool") return WORKING[last.tool] ?? "Working";
  if (last?.type === "route" && last.route !== "agent") return WORKING[last.route] ?? "Working";
  return "Thinking";
}

// What the status region says about the newest question.
function announcement(turn: Turn | undefined): string {
  if (!turn) return "";
  if (turn.error) return turn.error;
  if (turn.done?.emergency?.level === "crisis") return turn.done.emergency.message;
  if (turn.done) return "Answer ready.";
  return turn.draft ? "Writing the answer, not checked yet." : "Working on your question.";
}

type Opened = { turn: number; note: Note; citation: NoteCitation };

// Stops where asking again can help: the run gave no usable answer.
const RETRYABLE: DoneEvent["stop_reason"][] = ["max_steps", "time_budget", "empty_reply", "failed_check"];

// A click fills the box; nothing is sent until Ask is pressed.
const EXAMPLES = [
  "What did I write about stretching?",
  "How many notes did I write?",
  "Which body part has hurt the most?",
  "What did I write about running?",
];

// Project 4: chat with the agent. Project 4.1: the answer comes first, with clickable quotes;
// the steps it took are behind "Show steps" (a developer view).
export default function AgentPage({ visit }: { visit: number }) {
  const [conversationId] = useState(() => crypto.randomUUID()); // memory lives on the server, per id
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [running, setRunning] = useState(false);
  const [opened, setOpened] = useState<Opened | null>(null);
  const [opening, setOpening] = useState<number | null>(null); // the turn whose quote is loading
  const [factsSaved, setFactsSaved] = useState(0); // goes up when a fact is saved: the list below loads again
  const controller = useRef<AbortController | null>(null);
  const lookup = useRef(0); // number of the latest citation click: older lookups are ignored
  const [notesSaved, setNotesSaved] = useState(0); // goes up when a note is saved here: the counts reload
  const record = useRecord(visit === 0 ? 0 : visit + notesSaved);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => () => controller.current?.abort(), []);

  async function openCitation(turn: number, citation: NoteCitation) {
    const thisLookup = ++lookup.current;
    setOpening(turn);
    try {
      const note = await fetchNote(citation.note_id);
      if (thisLookup === lookup.current) setOpened({ turn, note, citation }); // still the latest click
    } catch (failure) {
      const error =
        failure instanceof NoteNotFound
          ? "This note was not found. It may have been deleted."
          : messageFor(failure, "Could not load that note. Is the AI service running?");
      if (thisLookup === lookup.current) update(turn, { error });
    } finally {
      if (thisLookup === lookup.current) setOpening(null);
    }
  }

  function closeNote() {
    lookup.current += 1; // a lookup still loading must not reopen it
    setOpening(null);
    setOpened(null);
  }

  function update(index: number, change: Partial<Turn> | ((turn: Turn) => Partial<Turn>)) {
    setTurns((all) =>
      all.map((turn, i) => (i === index ? { ...turn, ...(typeof change === "function" ? change(turn) : change) } : turn)),
    );
  }

  function handleEvent(index: number, event: TraceEvent) {
    if (event.type === "model_call" || event.type === "tool" || event.type === "check" || event.type === "route") update(index, (turn) => ({ steps: [...turn.steps, event] }));
    if (event.type === "text") update(index, (turn) => ({ draft: turn.draft + event.text }));
    if (event.type === "reset") update(index, { draft: "" });
    if (event.type === "emergency") update(index, { emergency: { level: event.level, message: event.message } });
    if (event.type === "done") update(index, { done: event, draft: "" });
    if (event.type === "error") update(index, { error: event.message });
  }

  async function ask(text: string) {
    const index = turns.length;
    const current = new AbortController();
    controller.current = current;
    setTurns((all) => [
      ...all,
      { question: text, steps: [], draft: "", done: null, emergency: null, error: "", decision: "", details: "", outcome: null, deciding: false, decided: false },
    ]);
    setQuestion("");
    setRunning(true);
    let finished = false;
    try {
      await streamTrace(
        conversationId,
        text,
        (event) => {
          if (event.type === "done" || event.type === "error") finished = true;
          handleEvent(index, event);
        },
        current.signal,
      );
      if (!finished) update(index, { error: "Connection lost." });
    } catch (error) {
      if (current.signal.aborted) return;
      update(index, {
        error:
          error instanceof InvalidQuestionError
            ? "The question was rejected. Check it isn't empty or longer than 2000 characters."
            : "Connection lost.",
      });
    } finally {
      if (controller.current === current) setRunning(false);
    }
  }

  async function decide(index: number, { key, tool }: { key: string; tool: string }, decision: "confirm" | "cancel") {
    const before = turns[index];
    // disabled at once: a double click sends nothing twice
    update(index, { deciding: true, decision: "", details: "", outcome: null });
    try {
      const result = await decideWrite(conversationId, key, decision);
      update(index, {
        decision: result.message,
        details: result.details ?? "",
        outcome: result.outcome,
        decided: result.outcome !== "still_running",
      });
      const saved = result.outcome === "ran" || result.outcome === "replayed";
      if (tool === "rememberFact" && saved) setFactsSaved((n) => n + 1);
      if (tool === "addNote" && saved) setNotesSaved((n) => n + 1);
    } catch (error) {
      // Failed: nothing was saved and the server kept the key, so Confirm again never saves twice. Unsure: see UnsureDecision.
      // A retry that fails says nothing about the first Confirm, which may have saved: the "Not sure" stays.
      if (before.outcome === "unsure") {
        update(index, { decision: before.decision, outcome: "unsure" });
        return;
      }
      if (error instanceof UnsureDecision) {
        update(index, TOO_SLOW[tool] ?? { decision: error.message, outcome: "unsure" });
        return;
      }
      update(index, { decision: error instanceof Error ? error.message : "Saving failed. Try again.", outcome: "refused" });
    } finally {
      update(index, { deciding: false });
    }
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    const text = question.trim();
    if (text && text.length <= MAX_QUESTION_LENGTH && !running) void ask(text);
  }

  return (
    <PageLayout
      title={
        <>
          Ask your journal <span className="badge">AI agent</span>
        </>
      }
      intro="Ask about your notes and PDFs, or tell it to save a note."
      rail={
        <>
          <ListCard
            title="How answers work"
            items={["They come from your notes and PDFs", "Quotes show where from", "Nothing is saved until you confirm"]}
          />
          <RecordCard {...record} />
        </>
      }
    >

      {/* Always on the page, so a screen reader hears each change once, politely, while focus stays in the
          input. The draft itself is not announced piece by piece: it is not checked yet. */}
      <p className="visually-hidden" role="status">
        {announcement(turns[turns.length - 1])}
      </p>

      {turns.map((turn, index) => (
        <section key={index} className="turn">
          <p className="question">
            <span className="visually-hidden">You: </span>
            {turn.question}
          </p>

          {/* A crisis: only the crisis message, nothing else ran. A medical emergency: the warning on top. */}
          {turn.done?.emergency?.level === "crisis" && (
            <div className="emergency crisis" role="alert">
              <p>{turn.done.emergency.message}</p>
            </div>
          )}
          {turn.done?.emergency?.level !== "crisis" && (turn.done?.emergency ?? turn.emergency) && (
            <div className="emergency" role="alert">
              <p>{(turn.done?.emergency ?? turn.emergency)!.message}</p>
            </div>
          )}

          {!turn.done && !turn.error && !turn.draft && <p className="thinking">{working(turn.steps)}…</p>}

          {/* Project 4.1: the answer as it is written. Only done.answer has passed the checks. */}
          {!turn.done && !turn.error && turn.draft && (
            <div className="answer draft" aria-busy="true">
              <p>{turn.draft}</p>
              <p className="unchecked">Writing… not checked yet</p>
            </div>
          )}

          {turn.done && turn.done.emergency?.level !== "crisis" && (
            <div className={turn.done.pending ? "answer bare" : "answer"}>
              {/* A proposed write shows the card instead: the same words, written by our code. */}
              {!turn.done.pending && <p>{turn.done.answer}</p>}
              {turn.done.stop_reason !== "answered" && turn.done.stop_reason !== "needs_confirmation" && (
                <p className="stopped">
                  {STOP_LABELS[turn.done.stop_reason]}
                  {RETRYABLE.includes(turn.done.stop_reason) && (
                    <button type="button" className="secondary retry" disabled={running} onClick={() => void ask(turn.question)}>
                      Ask again
                    </button>
                  )}
                </p>
              )}
              {turn.done.citations.length > 0 && (
                <p className="eyebrow">Sources</p>
              )}
              {turn.done.citations.length > 0 && (
                <ol className="sources" aria-label="Quotes from your notes">
                  {turn.done.citations.map((citation, citationIndex) => (
                    <li key={citationIndex}>
                      {isDocumentCitation(citation) ? (
                        // A PDF opens in the browser's own viewer, at the cited page.
                        <a className="cite" href={documentFileUrl(citation.document_id, citation.page)} target="_blank" rel="noopener noreferrer">
                          “{citation.quote}”
                          <span className="cite-source">
                            {[citation.title, `page ${citation.page}`, citation.section_title].filter(Boolean).join(" · ")}
                          </span>
                        </a>
                      ) : (
                        <button type="button" className="cite" onClick={() => void openCitation(index, citation)}>
                          “{citation.quote}”
                        </button>
                      )}
                    </li>
                  ))}
                </ol>
              )}
              {turn.done.pending && (
                <ConfirmCardView
                  card={turn.done.pending.card}
                  turn={turn}
                  onDecide={(decision) => void decide(index, turn.done!.pending!, decision)}
                />
              )}
            </div>
          )}

          {opened?.turn === index && (
            <section className="note">
              <h2>
                Note {opened.note.note_date ? shortDate(opened.note.note_date) : ""} {opened.note.body_part ? `· ${sentenceCase(opened.note.body_part)}` : ""}
              </h2>
              <p>
                {opened.note.text.slice(0, opened.citation.start)}
                <mark>{opened.note.text.slice(opened.citation.start, opened.citation.end)}</mark>
                {opened.note.text.slice(opened.citation.end)}
              </p>
              <button type="button" className="secondary" onClick={closeNote}>
                Close
              </button>
            </section>
          )}

          {opening === index && <p className="thinking">Opening the note…</p>}

          {turn.error && (
            <p className="error" role="alert">
              {turn.error}{" "}
              {!turn.done && (
                <button type="button" className="secondary retry" disabled={running} onClick={() => void ask(turn.question)}>
                  Try again
                </button>
              )}
            </p>
          )}


          {turn.steps.length > 0 && (
            <details className="steps">
              <summary>Show steps ({turn.steps.length})</summary>
              {turn.done && (
                <p className="totals">
                  <b>{turn.decided && turn.outcome ? DECIDED_LABELS[turn.outcome] : STOP_LABELS[turn.done.stop_reason]}</b> ·{" "}
                  {turn.done.model_calls} LLM{" "}
                  {turn.done.model_calls === 1 ? "call" : "calls"} · {turn.done.seconds.toFixed(1)} s ·{" "}
                  {turn.steps.filter((step) => step.type === "tool").length} tool steps
                </p>
              )}
              <ol className="trace">
                {turn.steps.map((step, stepIndex) => (
                  <TraceRow key={stepIndex} step={step} />
                ))}
              </ol>
            </details>
          )}
        </section>
      ))}

      <form onSubmit={handleSubmit} className="search-row">
        <input
          ref={input}
          type="search"
          placeholder="Ask about your injuries, search your records, or log a new note…"
          value={question}
          maxLength={MAX_QUESTION_LENGTH}
          onChange={(event) => setQuestion(event.target.value)}
        />
        <button type="submit" disabled={!question.trim() || running}>
          Ask
        </button>
      </form>

      <Facts version={factsSaved} />

      {turns.length === 0 && (
        <>
          <p className="eyebrow">Things you can ask</p>
          <ul className="examples">
            {EXAMPLES.map((example) => (
              <li key={example}>
                <button
                  type="button"
                  className="secondary"
                  onClick={() => {
                    setQuestion(example);
                    input.current?.focus();
                  }}
                >
                  {example}
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </PageLayout>
  );
}

// How a decision ended, as a word too, so it is never colour alone.
const RESULT: Record<Outcome, { label: string; tone: string }> = {
  ran: { label: "Done", tone: "done" },
  replayed: { label: "Done", tone: "done" },
  still_running: { label: "Still saving", tone: "waiting" },
  cancelled: { label: "Cancelled", tone: "cancelled" },
  left_pending: { label: "May still save", tone: "waiting" }, // an earlier Confirm may still finish
  refused: { label: "Failed", tone: "failed" },
  unsure: { label: "Not sure", tone: "waiting" }, // it ran out of time: it may still be saved
};

// Project 4.1: the confirm card. Every word on it comes from our code: the title, the exact text with
// hidden characters made visible, and the button. Nothing changes until the user presses it.
function ConfirmCardView({ card, turn, onDecide }: { card: ConfirmCard; turn: Turn; onDecide: (decision: "confirm" | "cancel") => void }) {
  const result = turn.outcome ? RESULT[turn.outcome] : null;
  return (
    <section className={`confirm-card${result ? ` tone-${result.tone}` : ""}`} aria-label={card.title}>
      <span className="pill state">{result ? result.label : "Needs your OK"}</span>
      <h3>{card.title}</h3>
      <p className="confirm-text">{card.text}</p>
      {/* The AI wrote the note, fact or SQL. The app shows it exactly as it will be used. */}
      <p className="confirm-note">Shown exactly as it will be used. Nothing changes until you press {card.action}.</p>
      {!turn.decided && (
        <div className="confirm-row">
          <button type="button" disabled={turn.deciding} onClick={() => onDecide("confirm")}>
            {turn.deciding ? "Working…" : card.action}
          </button>
          {/* The save may still finish, so Cancel could not promise "Not saved". */}
          {turn.outcome !== "unsure" && (
            <button type="button" className="secondary" disabled={turn.deciding} onClick={() => onDecide("cancel")}>
              Cancel
            </button>
          )}
        </div>
      )}
      {result && turn.decision && (
        <p className="decision" role="status">
          {/* The label above shows this word; a screen reader hears it with the message. */}
          <b className="visually-hidden">{result.label}:</b> {turn.decision}
        </p>
      )}
      {turn.details && (
        <details className="decision-details">
          <summary>Show the query and rows</summary>
          <pre>{turn.details}</pre>
        </details>
      )}
    </section>
  );
}

// An LLM call that sent back nothing: say so, and what happened next.
const EMPTY_LABELS = {
  asked_again: "empty reply, asked again",
  ran_notes: "empty reply, ran askNotes",
  stopped: "empty reply again, stopped",
} as const;

function TraceRow({ step }: { step: Step }) {
  if (step.type === "route") {
    const to =
      step.route === "agent"
        ? `sent to the agent (${step.reason})`
        : step.route === "code"
          ? "answered by code, no LLM call"
          : `ran ${step.route} directly, no LLM call (${step.reason})`;
    return (
      <li className="step route">
        <span className="kind">router</span> {to}
        <span className="time">{step.seconds.toFixed(2)} s</span>
      </li>
    );
  }
  if (step.type === "model_call") {
    const chose = step.empty
      ? EMPTY_LABELS[step.empty]
      : step.tools.length
        ? `chose ${step.tools.join(", ")}`
        : "wrote the answer";
    return (
      <li className="step model">
        <span className="kind">LLM call {step.n}</span> {chose}
        <span className="time">{step.seconds.toFixed(2)} s</span>
      </li>
    );
  }
  if (step.type === "check") {
    const passed = step.problems.length === 0;
    return (
      <li className={`step check status-${passed ? "ran" : "error"}`}>
        <span className="kind">check {step.round}</span> {passed ? "passed" : "failed"}
        {!passed && (
          <ul className="problems">
            {step.problems.map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        )}
      </li>
    );
  }
  return (
    <li className={`step tool status-${step.status}`}>
      <span className="kind">{step.tool}</span>
      {step.status !== "ran" && <span className="badge">{step.status.replace("_", " ")}</span>}
      <span className="time">{step.seconds.toFixed(2)} s</span>
      <div className="io">
        <span className="label">args</span>
        <code>{JSON.stringify(step.arguments)}</code>
      </div>
      {/* a failed tool's reason is shown open: closed, it looked empty */}
      <details className="io" open={step.status !== "ran"}>
        <summary>result</summary>
        <pre>{step.result}</pre>
      </details>
    </li>
  );
}

import { useEffect, useRef, useState, type FormEvent } from "react";
import SendButton from "../SendButton";
import { flushSync } from "react-dom";
import { fetchNote, NoteNotFound, type Note } from "../ask-notes/api";
import { documentFileUrl, shortDate } from "../documents/api";
import { sentenceCase } from "../journal/words";
import { messageFor } from "../server-message";
import {
  decideWrite,
  InvalidQuestionError,
  MAX_QUESTION_LENGTH,
  NOT_FOUND,
  streamTrace,
  UnsureDecision,
  type CheckEvent,
  type Citation,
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
import Icon from "../Icon";
import "./AgentPage.css";

type Step = ModelCallEvent | ToolEvent | CheckEvent | RouteEvent;

// unsure: a Confirm ran out of time, so nobody knows yet if it was saved.
type Outcome = ConfirmResult["outcome"] | "unsure";

type Turn = {
  question: string;
  steps: Step[]; // the live trace, in order
  shownQuote: number; // the source whose quote is open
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

// What the page says while the agent works. A finished tool means the model is thinking again.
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
  if (last?.type === "model_call" && last.tools.length) return WORKING[last.tools[0]] ?? "Working";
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

// A step once it has finished, as the open list says it.
const FINISHED: Record<string, string> = {
  askNotes: "Read your notes",
  searchNotes: "Searched your notes",
  askDatabase: "Looked through your journal",
  calculator: "Calculated",
  addNote: "Prepared the note",
  rememberFact: "Prepared the fact",
  askUser: "Asked you a question",
};

// working: the agent is busy, so its mark moves. now: it waits for you, so the mark stays still.
type Row = { label: string; state: "done" | "failed" | "retry" | "working" | "now"; time?: string };

// Only a finished decision gets a tick: one that may still save is waiting.
const OUTCOME_STATE: Record<Outcome, Row["state"]> = {
  ran: "done",
  replayed: "done",
  cancelled: "done",
  refused: "failed",
  still_running: "now",
  left_pending: "now",
  unsure: "now",
};

// Where a Confirm or Cancel stands.
function decisionRow(turn: Turn): Row {
  if (turn.deciding) return { label: "Working…", state: "working" };
  if (!turn.outcome) return { label: "Waiting for your OK", state: "now" };
  return { label: capital(DECIDED_LABELS[turn.outcome]), state: OUTCOME_STATE[turn.outcome] };
}

const capital = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

// The open list of steps: only what the agent reported, then what it is doing or waiting for.
function stepRows(turn: Turn): Row[] {
  const rows: Row[] = [];
  // A failed check the agent went on from is a retry. Only the one that ended the run failed.
  const last = turn.done?.stop_reason === "failed_check" ? turn.steps.findLast((step) => step.type === "check") : undefined;
  for (const step of turn.steps) {
    if (step.type === "tool" && step.status !== "repeated") {
      const time = `${step.seconds.toFixed(1)} s`;
      if (step.status === "ran") rows.push({ label: FINISHED[step.tool] ?? "Used a tool", state: "done", time });
      else {
        const why = step.status === "timed_out" ? "took too long" : "failed";
        rows.push({ label: `${WORKING[step.tool] ?? "Working"}: ${why}`, state: "failed", time });
      }
    }
    if (step.type === "check") {
      if (step.problems.length === 0) rows.push({ label: "Checked the answer", state: "done" });
      else if (step === last) rows.push({ label: "The answer did not pass a check", state: "failed" });
      else rows.push({ label: "Trying again", state: "retry" });
    }
  }
  if (!turn.done && !turn.error) {
    rows.push({ label: `${turn.draft ? "Writing the answer" : working(turn.steps)}…`, state: "working" });
  }
  if (turn.done?.pending) rows.push(decisionRow(turn));
  return rows;
}

// reveal: you asked for this note, so the page moves to its highlight.
type Opened = { turn: number; note: Note; citation: NoteCitation; reveal: boolean };

// Stops where asking again can help: the run gave no usable answer.
const RETRYABLE: DoneEvent["stop_reason"][] = ["max_steps", "time_budget", "empty_reply", "failed_check"];

// A click only starts the sentence in the box; nothing is sent until Ask is pressed.
const STARTERS = [
  {
    title: "Ask",
    text: "A question about your notes or PDFs",
    start: "What did I write about ",
    icon: "M21 12a8 8 0 0 1-11.6 7.1L3 21l1.9-6.4A8 8 0 1 1 21 12Z",
  },
  {
    title: "Save a note",
    text: "Nothing is saved until you confirm",
    start: "Save a note: ",
    icon: "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z",
  },
  { title: "Remember a fact", text: "Something it should keep in mind", start: "Remember that ", icon: "M6 4h12v17l-6-4-6 4Z" },
];

// Before the first question: a centred ask box. After it: each question with its steps and answer, its sources beside them.
export default function AgentPage({ askFor, onSearch }: {
  askFor: { text: string } | null; // words from Search, put in the box but not sent
  onSearch: (text: string) => void;
}) {
  const [conversationId] = useState(() => crypto.randomUUID()); // memory lives on the server, per id
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [running, setRunning] = useState(false);
  const [opened, setOpened] = useState<Opened | null>(null);
  const [opening, setOpening] = useState<number | null>(null); // the turn whose quote is loading
  const [noteProblem, setNoteProblem] = useState<{ turn: number; message: string } | null>(null); // why a note did not open
  const [factsSaved, setFactsSaved] = useState(0); // goes up when a fact is saved: the list below loads again
  const controller = useRef<AbortController | null>(null);
  const lookup = useRef(0); // number of the latest citation click: older lookups are ignored
  const [sourcesOf, setSourcesOf] = useState<number | null>(null); // the turn whose sources show; null: the newest
  const picked = useRef(false); // you chose a source while an answer ran: its own note must not take over
  const input = useRef<HTMLInputElement>(null);
  const panel = useRef<HTMLElement>(null); // the sources beside the answers
  const highlight = useRef<HTMLElement>(null); // the quoted words in the open note
  const newest = useRef<HTMLElement>(null); // the latest question and its answer

  useEffect(() => () => controller.current?.abort(), []);

  useEffect(() => {
    if (opened?.reveal) highlight.current?.scrollIntoView({ block: "nearest" });
  }, [opened]);

  // A follow-up is added below the earlier answers, often off the screen.
  useEffect(() => {
    if (turns.length > 1) newest.current?.scrollIntoView({ block: "start" });
  }, [turns.length]);

  const [seenAsk, setSeenAsk] = useState(askFor);
  if (askFor !== seenAsk) {
    setSeenAsk(askFor);
    setQuestion(askFor?.text.slice(0, MAX_QUESTION_LENGTH) ?? "");
  }
  useEffect(() => {
    if (askFor) input.current?.focus();
  }, [askFor]);

  // quiet: the page opened this note by itself, so a failure says nothing until you click the source.
  async function openCitation(turn: number, citation: NoteCitation, quiet = false) {
    const thisLookup = ++lookup.current;
    setOpening(turn);
    setOpened(null); // an earlier note left open would look like the source of this quote
    setNoteProblem(null);
    try {
      const note = await fetchNote(citation.note_id);
      if (thisLookup === lookup.current) setOpened({ turn, note, citation, reveal: !quiet }); // still the latest click
    } catch (failure) {
      if (quiet) return;
      const message =
        failure instanceof NoteNotFound
          ? "This note was not found. It may have been deleted."
          : messageFor(failure, "Could not load that note. Try again in a moment.");
      if (thisLookup === lookup.current) setNoteProblem({ turn, message });
    } finally {
      if (thisLookup === lookup.current) setOpening(null);
    }
  }

  function closeNote() {
    lookup.current += 1; // a lookup still loading must not reopen it
    setOpening(null);
    setOpened(null);
    setNoteProblem(null);
  }

  // A note quote opens its note beside the answer; a PDF quote is a link, so only the note closes.
  function showSource(index: number, shownQuote: number, citation: Citation) {
    picked.current = true;
    update(index, { shownQuote });
    if (isDocumentCitation(citation)) closeNote();
    else void openCitation(index, citation);
  }

  // The sources of an earlier answer.
  function showSourcesOf(index: number) {
    flushSync(() => setSourcesOf(index)); // the panel must hold these sources before the page moves to it
    // the button you pressed is gone now: focus and view go to what it showed
    panel.current?.focus({ preventScroll: true });
    panel.current?.scrollIntoView({ block: "nearest" });
    const citation = turns[index].done?.citations[turns[index].shownQuote];
    if (citation) showSource(index, turns[index].shownQuote, citation);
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
    if (event.type === "done") {
      update(index, { done: event, draft: "" });
      const first = event.citations[0];
      if (first && !isDocumentCitation(first) && !picked.current) void openCitation(index, first, true);
    }
    if (event.type === "error") update(index, { error: event.message });
  }

  async function ask(text: string) {
    const index = turns.length;
    const current = new AbortController();
    controller.current = current;
    setTurns((all) => [
      ...all,
      { question: text, steps: [], shownQuote: 0, draft: "", done: null, emergency: null, error: "", decision: "", details: "", outcome: null, deciding: false, decided: false },
    ]);
    setQuestion("");
    setRunning(true);
    setSourcesOf(null);
    closeNote();
    picked.current = false;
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

  // Leaving the stream also stops the run on the server. Nothing is saved without a Confirm.
  function stop() {
    controller.current?.abort();
    setRunning(false);
    update(turns.length - 1, { error: "Stopped.", draft: "" });
    input.current?.focus();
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
      // A TypeError is the browser's own "Failed to fetch": no answer came, so a Confirm that writes may have saved.
      if (error instanceof TypeError) {
        const unsure = decision === "confirm" && tool !== "askDatabase";
        update(index, unsure
          ? { decision: "The connection was lost, so it may have saved. Try again: it is never saved twice.", outcome: "unsure" }
          : { decision: "The connection was lost. Try again.", outcome: "refused" });
        return;
      }
      update(index, { decision: error instanceof Error ? error.message : "Saving failed. Try again.", outcome: "refused" });
    } finally {
      update(index, { deciding: false });
    }
  }

  // A card's sentence with nothing added yet is not a question.
  const unfinished = STARTERS.some((starter) => starter.start.trim() === question.trim());

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    const text = question.trim();
    if (text && text.length <= MAX_QUESTION_LENGTH && !running && !unfinished) void ask(text);
  }

  const empty = turns.length === 0;
  const shownIndex = sourcesOf ?? turns.length - 1;
  const shown = turns[shownIndex];
  const citations = shown?.done?.citations ?? [];

  return (
    <main>
      {/* Always on the page, so a screen reader hears each change once, politely, while focus stays in the
          input. The draft itself is not announced piece by piece: it is not checked yet. */}
      <p className="visually-hidden" role="status">
        {announcement(turns[turns.length - 1])}
      </p>

      {/* One tree before and after the first question, so the ask box keeps the focus. */}
      <div className={empty ? "start ask-start" : "columns"}>
        <div className="column">
          <header className={empty ? "page-head start-head" : "visually-hidden"}>
            <h1>
              Ask your journal <span className="badge">AI agent</span>
            </h1>
            {empty && <p>Ask about your notes and PDFs, or tell it to save a note.</p>}
          </header>

          {turns.map((turn, index) => {
            const crisis = turn.done?.emergency?.level === "crisis";
            const rows = stepRows(turn);
            return (
              <section key={index} className="turn" ref={index === turns.length - 1 ? newest : undefined}>
                <h2 className="question">
                  <span className="visually-hidden">You: </span>
                  {turn.question}
                </h2>

                {/* A crisis: only the crisis message, nothing else ran. A medical emergency: the warning on top. */}
                {crisis && (
                  <div className="emergency crisis" role="alert">
                    <p>{turn.done!.emergency!.message}</p>
                  </div>
                )}
                {!crisis && (turn.done?.emergency ?? turn.emergency) && (
                  <div className="emergency" role="alert">
                    <p>{(turn.done?.emergency ?? turn.emergency)!.message}</p>
                  </div>
                )}

                {!crisis && (rows.length > 0 || turn.steps.length > 0) && (
                  <div className="run">
                    {rows.length > 0 && (
                      <ul aria-label="What the agent did">
                        {rows.map((row, rowIndex) => (
                          <li key={rowIndex} className={row.state}>
                            <span className="mark-step" aria-hidden="true">
                              {row.state === "done" && "✓"}
                              {row.state === "failed" && "×"}
                              {row.state === "retry" && "↻"}
                              {row.state === "working" && (
                                <svg viewBox="0 0 32 20">
                                  <path pathLength={100} d="M1 11h8l3-6 5 12 3-8 2 2h9" />
                                </svg>
                              )}
                            </span>
                            {row.label}
                            {row.time && <span className="time">{row.time}</span>}
                          </li>
                        ))}
                      </ul>
                    )}
                    {turn.steps.length > 0 && (
                      <details className="steps">
                        <summary>Show details</summary>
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
                  </div>
                )}

                {/* The answer as it is written. Only done.answer has passed the checks. */}
                {!turn.done && !turn.error && turn.draft && (
                  <div className="answer draft" aria-busy="true">
                    <p>{turn.draft}</p>
                    <p className="unchecked">Writing… not checked yet</p>
                  </div>
                )}

                {turn.done && !crisis && (
                  <div className="answer">
                    {/* A proposed write shows the card instead: the same words, written by our code. */}
                    {!turn.done.pending && <p>{turn.done.answer}</p>}
                    {turn.done.stop_reason !== "answered" && turn.done.stop_reason !== "needs_confirmation" && (
                      <p className="stopped">
                        {/* A failed check is already said in the answer above. */}
                        {turn.done.stop_reason !== "failed_check" && STOP_LABELS[turn.done.stop_reason]}
                        {turn.done.stop_reason === "failed_check" && (
                          <button type="button" className="secondary retry" onClick={() => onSearch(turn.question)}>
                            Search your journal for this
                          </button>
                        )}
                        {RETRYABLE.includes(turn.done.stop_reason) && (
                          <button type="button" className="secondary retry" disabled={running} onClick={() => void ask(turn.question)}>
                            Ask again
                          </button>
                        )}
                      </p>
                    )}
                    {turn.done.answer === NOT_FOUND && (
                      <button type="button" className="secondary" onClick={() => onSearch(turn.question)}>
                        Search your journal for this
                      </button>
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

                {index !== shownIndex && !!turn.done?.citations.length && (
                  <button type="button" className="secondary other-sources" onClick={() => showSourcesOf(index)}>
                    Show sources
                  </button>
                )}
              </section>
            );
          })}

          <form onSubmit={handleSubmit} className={empty ? "search-row soft-box ask-box" : "search-row soft-box ask-line"}>
            <input
              ref={input}
              type="search"
              placeholder="Ask about your injuries…"
              value={question}
              maxLength={MAX_QUESTION_LENGTH}
              onChange={(event) => setQuestion(event.target.value)}
            />
            <SendButton label="Ask" disabled={!question.trim() || unfinished} onStop={running ? stop : undefined} />
          </form>

          {empty && (
            <>
              <ul className="starters">
                {STARTERS.map((starter) => (
                  <li key={starter.title}>
                    <button
                      type="button"
                      className="secondary"
                      onClick={() => {
                        setQuestion(starter.start);
                        input.current?.focus();
                      }}
                    >
                      <span className="starter-icon">
                        <Icon>
                          <path d={starter.icon} />
                        </Icon>
                      </span>
                      <span className="starter-title">{starter.title}</span>
                      <span className="starter-text">{starter.text}</span>
                    </button>
                  </li>
                ))}
              </ul>
              <p className="quiet">Answers come from your notes and PDFs, with the quotes they came from.</p>
            </>
          )}
        </div>

        {shown && shown.done?.emergency?.level !== "crisis" && (
          <aside className="side card" aria-label="Sources" ref={panel} tabIndex={-1}>
            <h2>Sources</h2>
            {turns.length > 1 && <p className="side-question">{shown.question}</p>}
            {citations.length === 0 ? (
              <p className="side-empty">{shown.done || shown.error ? "None for this one." : "They appear here when the answer is ready."}</p>
            ) : (
              <ol className="sources" aria-label="Quotes from your notes">
                {citations.map((citation, citationIndex) => {
                  const on = citationIndex === shown.shownQuote;
                  const body = (where: string) => (
                    <>
                      <span className="source-number">{citationIndex + 1}</span>
                      <span>
                        <q>{citation.quote}</q>
                        <span className="cite-source">{where}</span>
                      </span>
                    </>
                  );
                  return (
                    <li key={citationIndex}>
                      {isDocumentCitation(citation) ? (
                        // A PDF opens in the browser's own viewer, at the cited page.
                        <a
                          className="cite"
                          aria-current={on}
                          href={documentFileUrl(citation.document_id, citation.page)}
                          target="_blank"
                          rel="noopener noreferrer"
                          onClick={() => showSource(shownIndex, citationIndex, citation)}
                        >
                          {body(`${[citation.title, `page ${citation.page}`, citation.section_title].filter(Boolean).join(" · ")} · Open PDF`)}
                        </a>
                      ) : (
                        <button type="button" className="cite" aria-current={on} onClick={() => showSource(shownIndex, citationIndex, citation)}>
                          {body("From your note")}
                        </button>
                      )}
                    </li>
                  );
                })}
              </ol>
            )}

            {opened?.turn === shownIndex && (
              <section className="note">
                <h3>
                  Note {opened.note.note_date ? shortDate(opened.note.note_date) : ""} {opened.note.body_part ? `· ${sentenceCase(opened.note.body_part)}` : ""}
                </h3>
                <p>
                  {opened.note.text.slice(0, opened.citation.start)}
                  <mark ref={highlight}>{opened.note.text.slice(opened.citation.start, opened.citation.end)}</mark>
                  {opened.note.text.slice(opened.citation.end)}
                </p>
                <button
                  type="button"
                  className="secondary"
                  onClick={() => {
                    closeNote();
                    panel.current?.querySelector<HTMLElement>('[aria-current="true"]')?.focus(); // this button goes away
                  }}
                >
                  Close
                </button>
              </section>
            )}
            {opening === shownIndex && <p className="thinking">Opening the note…</p>}
            {noteProblem?.turn === shownIndex && (
              <p className="error" role="alert">
                {noteProblem.message}
              </p>
            )}
          </aside>
        )}

        <Facts version={factsSaved} />
      </div>
    </main>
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
      {/* The AI wrote the note, fact or SQL. The app shows it exactly as it will be used; a query is folded away. */}
      {turn.done?.pending?.tool === "askDatabase" ? (
        <>
          <p className="confirm-note">It only reads your journal. Nothing changes.</p>
          <details className="steps">
            <summary>Show the query</summary>
            <p className="confirm-text">{card.text}</p>
          </details>
        </>
      ) : (
        <>
          <p className="confirm-text">{card.text}</p>
          <p className="confirm-note">Shown exactly as it will be used. Nothing changes until you press {card.action}.</p>
        </>
      )}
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

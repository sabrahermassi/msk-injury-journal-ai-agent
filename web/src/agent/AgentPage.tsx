import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type FormEvent } from "react";
import Fold from "../Fold";
import SendButton from "../SendButton";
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
  type Found,
  type FoundEvent,
  type TraceEvent,
} from "./api";
import Facts from "./Facts";
import Icon from "../Icon";
import "./AgentPage.css";

type Step = ModelCallEvent | ToolEvent | CheckEvent | RouteEvent | FoundEvent;

// unsure: a Confirm ran out of time, so nobody knows yet if it was saved.
type Outcome = ConfirmResult["outcome"] | "unsure";

type Turn = {
  question: string;
  steps: Step[]; // the live trace, in order
  file: Found | null; // a file to read that no quote points at: picked by you, or while the agent works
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
  askNotes: "Reading your notes and PDFs",
  searchNotes: "Searching your notes",
  askDatabase: "Looking through your journal",
  calculator: "Calculating",
  addNote: "Preparing the note",
  rememberFact: "Preparing the fact",
};

// The agent's first choice, as a finished row.
const CHOSE: Record<string, string> = {
  askNotes: "Chose to read your notes",
  searchNotes: "Chose to search your notes",
  askDatabase: "Chose to look through your journal",
  calculator: "Chose to calculate",
  addNote: "Chose to prepare the note",
  rememberFact: "Chose to prepare the fact",
};

const foundKey = (item: Found) => (item.kind === "note" ? `note ${item.note_id}` : `pdf ${item.document_id} ${item.page}`);
const citedKey = (cited: Citation) => (isDocumentCitation(cited) ? `pdf ${cited.document_id} ${cited.page}` : `note ${cited.note_id}`);

function merge(before: Found[], more: Found[]): Found[] {
  const seen = new Set(before.map(foundKey));
  return [...before, ...more.filter((item) => !seen.has(foundKey(item)))];
}

const settled = (turn: Turn) => turn.done?.stop_reason === "answered";

const count = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

// "2 notes and 1 PDF page".
function counted(keys: string[]): string {
  const notes = keys.filter((key) => key.startsWith("note")).length;
  return [notes && count(notes, "note"), keys.length - notes && count(keys.length - notes, "PDF page")].filter(Boolean).join(" and ");
}

const citedKeys = (turn: Turn) => [...new Set((turn.done?.citations ?? []).map(citedKey))];

// Under a medical warning, "I could not find that in your notes." reads as an answer to the warning
function onlyTheWarning(turn: Turn): boolean {
  return turn.done?.emergency?.level === "medical" && turn.done.answer === NOT_FOUND;
}

// Only for an answer that also passed the agent's checks.
function resultLine(turn: Turn): string | null {
  if (onlyTheWarning(turn)) return null;
  const check = turn.steps.findLast((step) => step.type === "check");
  const cited = citedKeys(turn);
  if (!settled(turn) || !check || check.problems.length > 0 || !cited.length) return null;
  return `Quoted from ${counted(cited)} · ${turn.done!.seconds.toFixed(1)} s`;
}

// What the searches found, and anything quoted that none of them reported.
function filesOf(turn: Turn): Found[] {
  const found = turn.steps.reduce<Found[]>((all, step) => (step.type === "found" ? merge(all, step.items) : all), []);
  const quoted = (turn.done?.citations ?? []).map(
    (cited): Found =>
      isDocumentCitation(cited)
        ? { kind: "pdf", document_id: cited.document_id, page: cited.page, title: cited.title, date: cited.doc_date }
        : { kind: "note", note_id: cited.note_id, date: null, body_part: null },
  );
  return merge(found, quoted);
}

const fileName = (item: Found) =>
  item.kind === "pdf"
    ? item.title
    : [item.date && shortDate(item.date), item.body_part && sentenceCase(item.body_part)].filter(Boolean).join(" · ") || "Note";

function working(steps: Step[]): string {
  const last = steps[steps.length - 1];
  if (last?.type === "found") return "Reading and writing";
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
  askNotes: "Read your notes and PDFs",
  searchNotes: "Searched your notes",
  calculator: "Calculated",
  addNote: "Prepared the note",
  rememberFact: "Prepared the fact",
  askUser: "Asked you a question",
};

// working: the agent is busy, so its mark moves. now: it waits for you, so the mark stays still.
// Shown under the step: the query (sql), its rows (result), what a search found, or with used, what was quoted and what was not.
type Row = {
  label: string;
  state: "done" | "failed" | "retry" | "working" | "now";
  time?: string;
  detail?: string;
  sql?: string;
  result?: string;
  found?: Found[];
  used?: boolean;
};

// Under the first choice: what that tool does.
const CHOSE_DETAIL: Record<string, string> = {
  askNotes: "It picked the tool that reads your notes and PDFs.",
  searchNotes: "It picked the tool that lists notes about a topic.",
  askDatabase: "It picked the tool that counts and compares your notes.",
  calculator: "It picked the calculator.",
  addNote: "It picked the tool that prepares a note. Nothing is saved yet.",
  rememberFact: "It picked the tool that prepares a fact. Nothing is saved yet.",
};

// The words a finished tool was given, as the agent sent them.
function lookedFor(args: Record<string, unknown>): string | undefined {
  const words = args.question ?? args.query;
  return typeof words === "string" ? `Looked for “${words}”` : undefined;
}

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

// format_result in app/agent/database.py: "SQL: …", then "No rows.", or a count, the column names and one line per row.
function table(result: string): { label: string; columns: string[]; rows: string[][] } | null {
  const lines = result.split("\n");
  const at = lines.findIndex((line) => /^\d+ rows?\b.*:$/.test(line));
  // only without a count line: a cell may hold these words too
  if (at < 0) return lines.includes("No rows.") ? { label: "no rows", columns: [], rows: [] } : null;
  const columns = (lines[at + 1] ?? "").split(" | ");
  const rows = lines.slice(at + 2).map((line) => line.split(" | "));
  // a cell with a line break, or a result that was cut: shown as the text it is instead
  return rows.length === Number.parseInt(lines[at], 10) && rows.every((row) => row.length === columns.length) ? { label: lines[at].slice(0, -1), columns, rows } : null;
}

const ranRow = (result: string, time?: string): Row => {
  const parsed = table(result);
  return { label: parsed ? `Ran it: ${parsed.label}` : "Ran it", state: "done", time, result };
};

const queryRow = (args: Record<string, unknown>): Row => ({
  label: "Wrote a database query",
  state: "done",
  sql: typeof args.sql === "string" ? args.sql : undefined,
});

// The open list of steps: only what the agent reported, then what it is doing or waiting for.
function stepRows(turn: Turn): Row[] {
  if (turn.steps.length === 0 && !turn.done && turn.error) return [];
  // The emergency check is plain code that runs before the agent, on every question (router.answer).
  const emergency = turn.done?.emergency ?? turn.emergency;
  // a row only when a warning fired: the check misses wordings, so it never says that all is clear
  const rows: Row[] = emergency ? [{ label: "Checked for emergency signs", state: "done", detail: "A warning is shown above the answer." }] : [];
  // A failed check the agent went on from is a retry. Only the one that ended the run failed.
  const last = turn.done?.stop_reason === "failed_check" ? turn.steps.findLast((step) => step.type === "check") : undefined;
  const choice = turn.steps.find((step) => step.type === "model_call" && step.tools.length > 0);
  let search: Row | undefined; // the search whose words arrive with its tool step
  for (const step of turn.steps) {
    if (step === choice && step.type === "model_call" && CHOSE[step.tools[0]]) {
      rows.push({ label: CHOSE[step.tools[0]], state: "done", time: `${step.seconds.toFixed(1)} s`, detail: CHOSE_DETAIL[step.tools[0]] });
    }
    if (step.type === "found") {
      search = { label: "Searched your journal", state: "done" };
      const found: Row = { label: `Found ${counted(step.items.map(foundKey))}`, state: "done" };
      if (!settled(turn)) found.found = step.items;
      rows.push(search, found);
    }
    if (step.type === "tool" && step.status !== "repeated") {
      const time = `${step.seconds.toFixed(1)} s`;
      if (step.tool === "askDatabase") rows.push(queryRow(step.arguments));
      if (step.status !== "ran") {
        const why = step.status === "timed_out" ? "took too long" : "failed";
        rows.push({ label: `${WORKING[step.tool] ?? "Working"}: ${why}`, state: "failed", time });
      } else if (step.tool === "askDatabase") {
        rows.push(ranRow(step.result, time));
      } else {
        const words = lookedFor(step.arguments);
        const readFound = !!search && step.tool === "askNotes";
        if (search) search.detail = words;
        rows.push({ label: readFound ? "Read them together and wrote the answer" : (FINISHED[step.tool] ?? "Used a tool"), state: "done", time, detail: search ? undefined : words });
        search = undefined;
      }
    }
    if (step.type === "check") {
      if (step.problems.length === 0) rows.push({ label: "Checked the answer", state: "done", detail: "It passed the answer checks." });
      else if (step === last) rows.push({ label: "The answer did not pass a check", state: "failed", detail: `${step.problems.join(" ")} So it did not guess.` });
      else rows.push({ label: "Trying again", state: "retry", detail: step.problems.join(" ") });
    }
  }
  if (!turn.done && !turn.error) {
    const detail = turn.draft ? "It is checked before it is final." : undefined;
    rows.push({ label: `${turn.draft ? "Writing the answer" : working(turn.steps)}…`, state: "working", detail });
  }
  const files = filesOf(turn);
  if (settled(turn) && files.length) {
    const used = citedKeys(turn).length;
    const usedRow: Row = { label: used ? `Used ${used} of ${files.length}` : "Used none of them", state: "done", used: true };
    const check = rows.findLastIndex((row) => row.label === "Checked the answer");
    rows.splice(check < 0 ? rows.length : check, 0, usedRow);
  }
  const pending = turn.done?.pending;
  if (pending?.tool === "askDatabase") {
    rows.push(queryRow(pending.arguments));
    rows.push({ ...decisionRow(turn), detail: "It was not sure of the query, so it asked you first." });
    if (turn.details) rows.push(ranRow(turn.details), { label: "Answered", state: "done", detail: "From the rows only." });
  } else if (pending) {
    rows.push(decisionRow(turn));
  }
  return rows;
}

// Scrolled this close to the end of the newest answer still counts as reading along, in pixels.
const FOLLOW_SLACK = 40;

// reveal: you asked for this note, so the page moves to its highlight.
type Opened = { turn: number; note: Note; citation: NoteCitation | null; reveal: boolean };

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
export default function AgentPage({ visible, askFor, onSearch }: {
  visible: boolean;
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
  const picked = useRef(new Set<number>()); // the questions you chose a source of: each choice stays
  const viewed = useRef(0); // the question you are looking at: another one's answer must not take over
  const input = useRef<HTMLInputElement>(null);
  const panel = useRef<HTMLElement>(null); // the middle column: what is being read
  const historyPane = useRef<HTMLElement>(null);
  const [folded, setFolded] = useState(false); // the open question of the history, closed by you
  const [closed, setClosed] = useState(false); // you closed the middle column: only a press on a source opens it
  const [shownCard, setShownCard] = useState(0); // goes up when you press a PDF source
  const autoRead = useRef(false); // one found file already shows while this run works
  const highlight = useRef<HTMLElement>(null); // the quoted words in the open note
  const newest = useRef<HTMLElement>(null); // the latest question and its answer
  const thread = useRef<HTMLDivElement>(null);
  const follow = useRef(true); // false once you scroll away from the newest text

  useEffect(() => () => controller.current?.abort(), []);

  useEffect(() => {
    if (opened?.reveal) (opened.citation ? highlight : panel).current?.scrollIntoView({ block: "nearest" });
  }, [opened]);

  // In one column the PDF card is below the history.
  useEffect(() => {
    if (shownCard) panel.current?.scrollIntoView({ block: "nearest" });
  }, [shownCard]);

  // Beside the other columns the chat scrolls by itself; in one column, or while short, the page does.
  useEffect(() => {
    function onScroll() {
      const box = thread.current;
      const turn = newest.current;
      if (!box || !turn) return;
      if (box.scrollHeight > box.clientHeight) {
        follow.current = box.scrollHeight - box.scrollTop - box.clientHeight < FOLLOW_SLACK;
      } else {
        const { bottom } = turn.getBoundingClientRect();
        follow.current = bottom >= 0 && bottom <= window.innerHeight + FOLLOW_SLACK;
      }
    }
    document.addEventListener("scroll", onScroll, true); // capture: the chat's own scrolling does not bubble
    return () => document.removeEventListener("scroll", onScroll, true);
  }, []);

  const latest = turns[turns.length - 1];
  const warned = !!(latest?.emergency ?? latest?.done?.emergency);
  // A medical warning is at the top of the answer: it is shown once, and the text below must not push it off the screen.
  useLayoutEffect(() => {
    if (warned) newest.current?.scrollIntoView({ block: "start" });
  }, [turns.length, warned]);
  useLayoutEffect(() => {
    const box = thread.current;
    const turn = newest.current;
    if (warned || !follow.current || !box || !turn) return;
    if (box.scrollHeight > box.clientHeight) box.scrollTop = box.scrollHeight;
    // only ever downwards: the end still on screen may mean you are reading the steps below it
    else if (turn.getBoundingClientRect().bottom > window.innerHeight) turn.scrollIntoView({ block: "end" });
  }, [turns.length, latest?.draft, latest?.done, latest?.error, latest?.decision, warned]);

  const [seenAsk, setSeenAsk] = useState(askFor);
  if (askFor !== seenAsk) {
    setSeenAsk(askFor);
    setQuestion(askFor?.text.slice(0, MAX_QUESTION_LENGTH) ?? "");
  }
  useEffect(() => {
    if (askFor) input.current?.focus();
  }, [askFor]);

  // quiet: the page opened this note by itself, so a failure says nothing until you click the source.
  async function openNote(turn: number, noteId: number, citation: NoteCitation | null, quiet = false) {
    const thisLookup = ++lookup.current;
    setOpening(turn);
    setOpened(null); // an earlier note left open would look like the source of this quote
    setNoteProblem(null);
    try {
      const note = await fetchNote(noteId);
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

  // A note opens in the middle column. A PDF shows a card there, with a link that opens the file.
  function showSource(index: number, shownQuote: number, citation: Citation) {
    setClosed(false);
    if (isDocumentCitation(citation)) setShownCard((times) => times + 1);
    readSource(index, shownQuote, citation);
  }

  function readSource(index: number, shownQuote: number, citation: Citation) {
    picked.current.add(index);
    update(index, { shownQuote, file: null });
    if (isDocumentCitation(citation)) {
      closeNote();
    } else {
      void openNote(index, citation.note_id, citation);
    }
  }

  function showFile(index: number, item: Found) {
    const citations = turns[index].done?.citations ?? [];
    const quote = citations.findIndex((cited) => citedKey(cited) === foundKey(item));
    if (quote >= 0) return showSource(index, quote, citations[quote]);
    setClosed(false);
    picked.current.add(index);
    update(index, { file: item });
    if (item.kind === "note") void openNote(index, item.note_id, null);
    else {
      setShownCard((times) => times + 1);
      closeNote();
    }
  }

  // A question of the history: open its steps and what it read, or close the one that is open.
  function showTurn(index: number) {
    if (index === shownIndex) return setFolded(!folded);
    setFolded(false);
    setSourcesOf(index);
    viewed.current = index;
    const { file, done, shownQuote } = turns[index];
    const citation = done?.citations[shownQuote];
    // A file of a finished question is one you picked; the running question's file may be its own.
    if (file && !(running && index === turns.length - 1)) picked.current.add(index);
    if (file?.kind === "note") void openNote(index, file.note_id, null); // a found file picked over the quotes
    else if (!file && citation) readSource(index, shownQuote, citation);
    else closeNote();
  }

  function update(index: number, change: Partial<Turn> | ((turn: Turn) => Partial<Turn>)) {
    setTurns((all) =>
      all.map((turn, i) => (i === index ? { ...turn, ...(typeof change === "function" ? change(turn) : change) } : turn)),
    );
  }

  function handleEvent(index: number, event: TraceEvent) {
    if (event.type === "model_call" || event.type === "tool" || event.type === "check" || event.type === "route" || event.type === "found") update(index, (turn) => ({ steps: [...turn.steps, event] }));
    // While the agent works, the middle column shows one of the files it found.
    if (event.type === "found" && picked.current.size === 0 && !autoRead.current && event.items.length) {
      const [first] = event.items;
      autoRead.current = true;
      update(index, { file: first });
      if (first.kind === "note") void openNote(index, first.note_id, null, true);
    }
    if (event.type === "text") update(index, (turn) => ({ draft: turn.draft + event.text }));
    if (event.type === "reset") update(index, { draft: "" });
    if (event.type === "emergency") update(index, { emergency: { level: event.level, message: event.message } });
    if (event.type === "done") {
      update(index, { done: event, draft: "" });
      const first = event.citations[0];
      if (!picked.current.has(index) && viewed.current === index && first && !isDocumentCitation(first)) {
        update(index, { file: null }); // the file shown while it ran
        void openNote(index, first.note_id, first, true);
      } else dropAutoRead(index);
    }
    if (event.type === "error") {
      update(index, { error: event.message });
      dropAutoRead(index);
    }
  }

  // The file a run opened by itself goes when it ends. One you picked in this question stays.
  function dropAutoRead(index: number) {
    if (picked.current.has(index)) return;
    update(index, { file: null });
    if (viewed.current === index) closeNote();
    else setOpened((current) => (current?.turn === index ? null : current)); // what you read elsewhere stays open
  }

  async function ask(text: string) {
    const index = turns.length;
    const current = new AbortController();
    controller.current = current;
    setTurns((all) => [
      ...all,
      { question: text, steps: [], file: null, shownQuote: 0, draft: "", done: null, emergency: null, error: "", decision: "", details: "", outcome: null, deciding: false, decided: false },
    ]);
    setQuestion("");
    setRunning(true);
    setSourcesOf(null);
    closeNote();
    follow.current = true;
    picked.current.clear();
    viewed.current = index;
    autoRead.current = false;
    setFolded(false);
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
      if (!finished) {
        update(index, { error: "Connection lost." });
        dropAutoRead(index);
      }
    } catch (error) {
      if (current.signal.aborted) return;
      update(index, {
        error:
          error instanceof InvalidQuestionError
            ? "The question was rejected. Check it isn't empty or longer than 2000 characters."
            : "Connection lost.",
      });
      dropAutoRead(index);
    } finally {
      if (controller.current === current) setRunning(false);
    }
  }

  // Leaving the stream also stops the run on the server. Nothing is saved without a Confirm.
  function stop() {
    controller.current?.abort();
    setRunning(false);
    update(turns.length - 1, { error: "Stopped.", draft: "" });
    dropAutoRead(turns.length - 1);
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
  const wide = useWide();
  const working = !!shown && !shown.done && !shown.error;
  const desk = !!shown && shown.done?.emergency?.level !== "crisis"; // the two columns beside the chat
  const quote = shown?.file ? undefined : citations[shown?.shownQuote ?? 0];
  const reading = opened?.turn === shownIndex ? opened : null;

  // No empty middle column: a counted or saved answer has nothing to read.
  const hasRead = desk && !closed && (citations.length > 0 || !!shown.file || !!reading || noteProblem?.turn === shownIndex || opening === shownIndex);

  const readColumn = hasRead && (
      <aside className="column card pane reading" aria-label="Sources" ref={panel} tabIndex={-1} key="read">
        <div className="pane-head">
          <h2>{working ? "Reading" : quote ? `Quote ${shown.shownQuote + 1} of ${citations.length}` : "Source"}</h2>
          {working && shown.file && <small>One of the files it found</small>}
          <button
            type="button"
            className="secondary pane-close"
            aria-label="Close the source"
            onClick={() => {
              setClosed(true);
              historyPane.current?.focus({ preventScroll: true }); // not the ask box: that opens a phone's keyboard
            }}
          >
            ×
          </button>
        </div>
        <div className="paper-wrap">
          {quote && isDocumentCitation(quote) ? (
            <article className="paper">
              <h3>{quote.title}</h3>
              <p className="meta">{["PDF", `page ${quote.page}`, quote.section_title].filter(Boolean).join(" · ")}</p>
              <p>
                <mark>{quote.quote}</mark>
              </p>
              <a href={documentFileUrl(quote.document_id, quote.page)} target="_blank" rel="noopener noreferrer">Open PDF</a>
            </article>
          ) : shown.file?.kind === "pdf" ? (
            <article className="paper">
              <h3>{shown.file.title}</h3>
              <p className="meta">PDF · page {shown.file.page}</p>
              <p>Found by the search. Open it to read the page.</p>
              <a href={documentFileUrl(shown.file.document_id, shown.file.page)} target="_blank" rel="noopener noreferrer">Open PDF</a>
            </article>
          ) : reading ? (
            <article className="paper note">
              <h3>{reading.note.body_part ? sentenceCase(reading.note.body_part) : "Note"}</h3>
              <p className="meta">
                {["Your note", reading.note.note_date && shortDate(reading.note.note_date), reading.note.severity && `pain ${reading.note.severity} out of 10`]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
              <p>
                {reading.citation ? (
                  <>
                    {reading.note.text.slice(0, reading.citation.start)}
                    <mark ref={highlight}>{reading.note.text.slice(reading.citation.start, reading.citation.end)}</mark>
                    {reading.note.text.slice(reading.citation.end)}
                  </>
                ) : (
                  reading.note.text
                )}
              </p>
            </article>
          ) : (
            <p className="side-empty">
              {opening === shownIndex ? "Opening the note…" : null}
            </p>
          )}
          {noteProblem?.turn === shownIndex && (
            <p className="error" role="alert">
              {noteProblem.message}
            </p>
          )}
        </div>
      </aside>
  );

  const workColumn = desk && (
      <div className="column rail-work" key="work">
        <section className="card pane run" aria-label="Agent history" ref={historyPane} tabIndex={-1}>
          <div className="pane-head">
            <h2>Agent history</h2>
            <small>this visit</small>
          </div>
          {turns.map((turn, index) => {
            if (turn.done?.emergency?.level === "crisis") return null;
            const open = index === shownIndex && !folded;
            const rows = stepRows(turn);
            const time = turn.done ? `${turn.done.seconds.toFixed(1)} s` : turn.error ? "stopped" : "working…";
            return (
              <div className="visit" key={index}>
                <h3>
                  <button type="button" className="visit-head" aria-expanded={open} onClick={() => showTurn(index)}>
                    <span>{turn.question}</span>
                    <small>{open ? time : `${count(rows.length, "step")} · ${time}`}</small>
                  </button>
                </h3>
                <Fold open={open}>
                  <Steps
                    turn={turn}
                    rows={rows}
                    current={turn.file ? foundKey(turn.file) : turn.shownQuote}
                    onQuote={(quoteIndex, citation) => showSource(index, quoteIndex, citation)}
                    onFile={(item) => showFile(index, item)}
                  />
                </Fold>
              </div>
            );
          })}
        </section>
      </div>
  );

  return (
    <main>
      {/* Always on the page, so a screen reader hears each change once, politely, while focus stays in the
          input. The draft itself is not announced piece by piece: it is not checked yet. */}
      <p className="visually-hidden" role="status">
        {announcement(turns[turns.length - 1])}
      </p>

      {/* One tree before and after the first question, so the ask box keeps the focus. */}
      <div className={empty ? "start ask-start" : !desk ? "desk alone" : hasRead ? "desk" : "desk no-reading"}>
        <div className="column chat" key="chat">
          <div className={empty ? "chat-start" : "card pane"}>
            <header className={empty ? "page-head start-head" : "pane-head"}>
              <h1>
                Ask your journal <span className="badge">AI agent</span>
              </h1>
              {empty && <p>Ask about your notes and PDFs, or tell it to save a note.</p>}
            </header>

            <div className="thread" ref={thread}>
              {turns.map((turn, index) => {
                const crisis = turn.done?.emergency?.level === "crisis";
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
                        {!turn.done.pending && !onlyTheWarning(turn) && <p>{turn.done.answer}</p>}
                        {resultLine(turn) && (
                          <p className="result-line">
                            <span className="badge">✓ Passed the checks</span> {resultLine(turn)}
                          </p>
                        )}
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
                        {turn.done.answer === NOT_FOUND && !onlyTheWarning(turn) && (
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

                  </section>
                );
              })}
            </div>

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
                <p className="quiet">It searches your notes, reads your PDFs, and saves only after your OK.</p>
              </>
            )}

            <Facts visible={visible} version={factsSaved} />
          </div>
        </div>

        {/* In one column the steps come before what is being read; beside each other, after it. */}
        {desk && (wide ? [readColumn, workColumn] : [workColumn, readColumn])}
      </div>
    </main>
  );
}

// The panel sits beside the answers from this width; below it, under them (see AgentPage.css).
const WIDE = "(min-width: 1101px)";

function useWide(): boolean {
  return useSyncExternalStore(
    (changed) => {
      const query = window.matchMedia(WIDE);
      query.addEventListener("change", changed);
      return () => query.removeEventListener("change", changed);
    },
    () => window.matchMedia(WIDE).matches,
  );
}

type StepsProps = {
  turn: Turn;
  rows: Row[];
  current: string | number; // the file picked, or the number of the quote that is open
  onQuote: (index: number, citation: Citation) => void;
  onFile: (item: Found) => void;
};

// Every step of one question, one under the other. The developer's log is folded below.
function Steps({ turn, rows, current, onQuote, onFile }: StepsProps) {
  const files = filesOf(turn);
  const used = citedKeys(turn);
  const nameOf = (key: string) => {
    const item = files.find((file) => foundKey(file) === key);
    return item ? fileName(item) : "Note";
  };
  return (
    <>
      <ul className="flow" aria-label="What the agent did">
        {rows.map((row, rowIndex) => {
          const listed = row.used ? files.filter((item) => !used.includes(foundKey(item))) : row.found;
          const parsed = row.result ? table(row.result) : null;
          return (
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
              <span className="step-label">{row.label}</span>
              {row.time && <span className="time">{row.time}</span>}
              {row.detail && <p>{row.detail}</p>}
              {row.sql && <pre className="step-body sql">{row.sql}</pre>}
              {row.result && !parsed && <pre className="step-body sql">{row.result}</pre>}
              {parsed && parsed.rows.length > 0 && (
                <div className="step-body rows">
                  <table>
                    <thead>
                      <tr>
                        {parsed.columns.map((column, i) => (
                          <th key={i}>{column}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {parsed.rows.map((cells, i) => (
                        <tr key={i}>
                          {cells.map((cell, j) => (
                            <td key={j}>{cell}</td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {row.used && turn.done!.citations.length > 0 && (
                <ul className="step-body used" aria-label="Quotes from your notes">
                  {turn.done!.citations.map((citation, i) => (
                    <li key={i}>
                      <button type="button" className="use" aria-current={current === i} onClick={() => onQuote(i, citation)}>
                        <b>{nameOf(citedKey(citation))}</b>
                        <small>{isDocumentCitation(citation) ? `PDF p. ${citation.page}` : "Note"}</small>
                        <q>{citation.quote}</q>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              {listed && listed.length > 0 && (
                <ul className="step-body used" aria-label={row.used ? "Read, not used" : "Found"}>
                  {listed.map((item) => (
                    <li key={foundKey(item)}>
                      <button type="button" className="use" aria-current={current === foundKey(item)} onClick={() => onFile(item)}>
                        <b>{fileName(item)}</b>
                        <small>{row.used ? "not used" : item.kind === "pdf" ? `PDF p. ${item.page}` : "Note"}</small>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
      {turn.steps.length > 0 && (
        <details className="steps">
          <summary>Technical log</summary>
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
    </>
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
          {turn.decided ? (
            (turn.outcome === "ran" || turn.outcome === "replayed") && <p className="confirm-note">The query and what it returned are in the agent history.</p>
          ) : (
            <>
              <p className="confirm-note">It only reads your journal. Nothing changes.</p>
              <details className="steps">
                <summary>Show the query</summary>
                <p className="confirm-text">{card.text}</p>
              </details>
            </>
          )}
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
  if (step.type === "found") {
    return (
      <li className="step">
        <span className="kind">search</span> found {counted(step.items.map(foundKey))}
      </li>
    );
  }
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

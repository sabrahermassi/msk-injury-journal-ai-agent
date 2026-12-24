import { useEffect, useRef, useState } from "react";
import { fetchNote } from "../ask-notes/api";
import { messageFor } from "../server-message";
import { documentFileUrl, shortDate } from "../documents/api";
import PageLayout from "../PageLayout";
import BodyPartsCard from "./BodyPartsCard";
import RecordCard from "./RecordCard";
import Failed from "./Failed";
import { fetchHighlights, fetchSummary, type Highlights, type InjurySummary, type SummaryDocument, type SummaryNote } from "./api";
import "./SummaryPage.css";

const NOT_RECORDED = "not recorded";

type Entry = { key: string; date: string | null; note?: SummaryNote; document?: SummaryDocument };

// Notes and PDFs of one injury in one list, oldest first, the ones without a date last. Python sends each list in that order.
function entriesOf(injury: InjurySummary): Entry[] {
  const all: Entry[] = [
    ...injury.notes.map((note) => ({ key: `n${note.note_id}`, date: note.note_date, note })),
    ...injury.documents.map((document) => ({ key: `d${document.document_id}`, date: document.doc_date, document })),
  ];
  return all.sort((a, b) => (a.date === null ? 1 : 0) - (b.date === null ? 1 : 0) || (a.date ?? "").localeCompare(b.date ?? ""));
}

function title(bodyPart: string | null): string {
  if (bodyPart === null) return "Body part not recorded";
  return bodyPart.charAt(0).toUpperCase() + bodyPart.slice(1);
}

function Field({ label, value }: { label: string; value: string | null }) {
  return (
    <p className="sum-field">
      <span>{label}</span> {value ?? <em>{NOT_RECORDED}</em>}
    </p>
  );
}

function NoteEntry({ note }: { note: SummaryNote }) {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  const latest = useRef(0); // the newest request for this note: an older answer arriving late is ignored

  function toggle() {
    if (open) {
      setOpen(false);
      return;
    }
    setOpen(true);
    if (text !== null) return;
    const mine = ++latest.current;
    fetchNote(note.note_id)
      .then((found) => {
        if (mine !== latest.current) return;
        setText(found.text);
        setError("");
      })
      .catch((failure: unknown) => {
        if (mine === latest.current) setError(messageFor(failure, "Could not load this note."));
      });
  }

  return (
    <>
      <p className="sum-line">
        <strong>Note</strong>
        {" · "}pain {note.severity ?? <em>{NOT_RECORDED}</em>}
        {note.side && ` · ${note.side} side`}
        {" · cause: "}
        {note.cause ?? <em>{NOT_RECORDED}</em>}
      </p>
      <button type="button" className="sum-link" onClick={toggle} aria-expanded={open}>
        {open ? "Hide note" : "Show note"}
      </button>
      {open && error && <p className="error">{error}</p>}
      {open && !error && <blockquote className="sum-note">{text ?? "Loading…"}</blockquote>}
    </>
  );
}

function DocumentEntry({ document }: { document: SummaryDocument }) {
  return (
    <>
      <p className="sum-line">
        <strong>PDF</strong>
        {" · "}
        {document.title}
        {document.side && ` · ${document.side} side`}
      </p>
      <Field label="Doctor" value={document.doctor} />
      <Field label="Diagnosis" value={document.diagnosis} />
      <Field label="Medications" value={document.medications} />
      <Field label="Follow-ups" value={document.follow_ups} />
      <a className="sum-link" href={documentFileUrl(document.document_id)} target="_blank" rel="noopener noreferrer">
        Open PDF
      </a>
    </>
  );
}

const CATEGORY_WORDS = { treatment: "Treatment", effect: "Effect", limit: "Limit" };

// Layer 2, on demand: sentences the AI picked from this injury's notes. The page shows the sentence itself, word for word:
// Python has already checked that each one is in the note it names. The AI writes nothing here.
function HighlightsSection({
  injury,
  dateFrom,
  dateTo,
  loadedAt,
  busy,
  setBusy,
}: {
  injury: InjurySummary;
  dateFrom: string;
  dateTo: string;
  loadedAt: number; // goes up each time the summary loads: the notes may have changed since a result was picked
  busy: boolean; // some card is asking the model: one request at a time, because the one local model is slow
  setBusy: (busy: boolean) => void;
}) {
  // What a result belongs to: the date range and the load of the summary it was asked after. When either changes (a note
  // moved, a date corrected), the result on screen is no longer shown and a request still running is ignored.
  const range = `${dateFrom}|${dateTo}|${loadedAt}`;
  const [loadingFor, setLoadingFor] = useState<string | null>(null);
  const [found, setFound] = useState<{ range: string; result: Highlights } | null>(null);
  const [failed, setFailed] = useState<{ range: string; message: string } | null>(null);
  const latest = useRef(0); // the newest request of this card: an older answer arriving late is ignored
  const loading = loadingFor === range;
  const result = found?.range === range ? found.result : null; // a result for another range or other notes is not shown
  const error = failed?.range === range ? failed.message : "";

  function load() {
    const mine = ++latest.current;
    setLoadingFor(range);
    setFailed(null);
    setBusy(true);
    fetchHighlights(injury.body_part, dateFrom, dateTo)
      .then((answer) => mine === latest.current && setFound({ range, result: answer }))
      .catch((failure: Error) => mine === latest.current && setFailed({ range, message: failure.message }))
      .finally(() => {
        setBusy(false);
        if (mine === latest.current) setLoadingFor(null);
      });
  }

  return (
    <div className="sum-highlights">
      <button type="button" className="sum-link sum-highlights-button" onClick={load} disabled={busy || injury.note_count === 0}>
        {result ? "Pick again" : "Show treatments and effects"}
      </button>
      {loading && <p className="loading">Reading the notes… this can take up to half a minute.</p>}
      {error && <p className="error">{error}</p>}
      {result && !loading && (
        <>
          <p className="sum-hint">Picked by AI, quoted from your notes.</p>
          {result.status === "could_not_check" && (
            <p className="empty">No highlights could be shown. The AI's answer could not be checked against your notes, so nothing from it is shown. Try picking highlights again.</p>
          )}
          {result.status === "none_found" && <p className="empty">The AI found no treatments, effects or limits in these notes.</p>}
          {result.highlights.length > 0 && (
            <ul className="sum-picks">
              {result.highlights.map((pick) => (
                <li key={`${pick.note_id}-${pick.quote}`}>
                  <span className="sum-tag">{CATEGORY_WORDS[pick.category]}</span>
                  <span className="sum-date">{pick.note_date ? shortDate(pick.note_date) : "No date"}</span>
                  <q>{pick.quote}</q> <a href={`#entry-n${pick.note_id}`}>Go to note</a>
                </li>
              ))}
            </ul>
          )}
          {result.notes_in_range > result.notes_read && (
            <p className="sum-hint">Read the newest {result.notes_read} of {result.notes_in_range} notes.</p>
          )}
        </>
      )}
    </div>
  );
}

function InjuryCard({
  injury,
  dateFrom,
  dateTo,
  loadedAt,
  busy,
  setBusy,
}: {
  injury: InjurySummary;
  dateFrom: string;
  dateTo: string;
  loadedAt: number;
  busy: boolean;
  setBusy: (busy: boolean) => void;
}) {
  const range =
    injury.first_date && injury.last_date
      ? injury.first_date === injury.last_date
        ? shortDate(injury.first_date)
        : `${shortDate(injury.first_date)} to ${shortDate(injury.last_date)}`
      : null;
  return (
    <section className="sum-card">
      <h2>{title(injury.body_part)}</h2>
      <p className="sum-facts">
        {range ?? <em>No dates recorded</em>}
        {" · "}
        {injury.note_count} {injury.note_count === 1 ? "note" : "notes"}
        {" · "}
        {injury.documents.length} {injury.documents.length === 1 ? "PDF" : "PDFs"}
        {" · highest pain "}
        {injury.highest_severity ?? <em>{NOT_RECORDED}</em>}
        {" · latest pain "}
        {injury.latest_severity ?? <em>{NOT_RECORDED}</em>}
      </p>
      {injury.pain_change && <p className="sum-trend">{injury.pain_change.text}</p>}
      <HighlightsSection injury={injury} dateFrom={dateFrom} dateTo={dateTo} loadedAt={loadedAt} busy={busy} setBusy={setBusy} />
      <ol className="sum-entries">
        {entriesOf(injury).map((entry) => (
          <li key={entry.key} id={`entry-${entry.key}`}>
            <span className="sum-date">{entry.date ? shortDate(entry.date) : "No date"}</span>
            <div>
              {entry.note && <NoteEntry note={entry.note} />}
              {entry.document && <DocumentEntry document={entry.document} />}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}

// The numbers come from plain code. Only the "Show treatments and effects" button uses a language model, and says so.
// `visit` goes up each time the page is shown: the summary reloads.
export default function SummaryPage({ visit }: { visit: number }) {
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [injuries, setInjuries] = useState<InjurySummary[] | null>(null);
  const [error, setError] = useState("");
  const [shownFor, setShownFor] = useState(""); // the range the cards on screen were loaded for
  const [loadedAt, setLoadedAt] = useState(0); // how many times the summary has loaded: a card's highlights are tied to it
  const [attempt, setAttempt] = useState(0); // "Try again" adds one
  const [highlightsBusy, setHighlightsBusy] = useState(false); // one "Show treatments and effects" request at a time
  const backwards = dateFrom !== "" && dateTo !== "" && dateFrom > dateTo;
  const loaded = injuries !== null && shownFor === `${dateFrom}|${dateTo}`; // the cards on screen are for the range chosen

  useEffect(() => {
    if (visit === 0 || backwards) return; // not shown yet, or a range that can't be read
    let current = true; // false once a newer request started: a late, older answer is ignored
    fetchSummary(dateFrom, dateTo)
      .then((found) => {
        if (!current) return;
        setInjuries(found);
        setShownFor(`${dateFrom}|${dateTo}`);
        setLoadedAt((n) => n + 1);
        setError("");
      })
      .catch((failure: Error) => {
        if (current) setError(failure.message);
      });
    return () => {
      current = false;
    };
  }, [visit, dateFrom, dateTo, backwards, attempt]);

  return (
    <PageLayout
      title="Doctor summary"
      intro={`Your injuries at a glance, to show at a visit. Every line comes from your saved notes and PDFs, and the numbers are worked out by plain code, not by an AI. "Show treatments and effects" is the only part an AI helps with.`}
      rail={
        !backwards && loaded && (
          <>
            <RecordCard injuries={injuries} />
            <BodyPartsCard title="Injuries here" injuries={injuries} />
          </>
        )
      }
    >

      <div className="filters summary-filters">
        <label>
          From
          <input type="date" value={dateFrom} onChange={(event) => setDateFrom(event.target.value)} />
        </label>
        <label>
          To
          <input type="date" value={dateTo} onChange={(event) => setDateTo(event.target.value)} />
        </label>
        <button type="button" className="summary-print" onClick={() => window.print()}>
          Print
        </button>
      </div>
      {(dateFrom || dateTo) && <p className="sum-hint">Notes and PDFs without a date are left out when you pick dates.</p>}

      {injuries !== null && !error && !backwards && !loaded && <p className="loading">Updating…</p>}
      {backwards && <p className="error">"From" is after "To". Change one of the dates.</p>}
      {error && <Failed message={error} onRetry={() => setAttempt((n) => n + 1)} />}
      {!error && !backwards && injuries === null && visit > 0 && <p className="loading">Loading your summary…</p>}
      {!error && !backwards && loaded && injuries.length === 0 && (
        <p className="empty">No notes or PDFs {dateFrom || dateTo ? "in this range" : "yet"}.</p>
      )}
      {!backwards && loaded && injuries.map((injury) => <InjuryCard key={injury.body_part ?? "__unnamed"} injury={injury} dateFrom={dateFrom} dateTo={dateTo} loadedAt={loadedAt} busy={highlightsBusy} setBusy={setHighlightsBusy} />)}
    </PageLayout>
  );
}

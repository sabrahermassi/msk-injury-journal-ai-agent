import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import PageLayout from "../PageLayout";
import SendButton from "../SendButton";
import BodyPartsCard from "./BodyPartsCard";
import Failed from "./Failed";
import LatestNotes from "./LatestNotes";
import NoteList from "./NoteList";
import RecordCard from "./RecordCard";
import PainSlider from "./PainSlider";
import { sentenceCase } from "./words";
import { useRecord } from "./useRecord";
import { fetchDocuments, type SavedDocument } from "../documents/api";
import { messageFor } from "../server-message";
import { fetchBodyParts, fetchNotes, type JournalFilters, type JournalNote } from "./api";
import "./JournalPage.css";

// The date choices that count back from today, in days. "own" shows the two date boxes instead.
const DATE_RANGES = [
  ["30", "Last 30 days"],
  ["90", "Last 3 months"],
  ["365", "Last year"],
] as const;

function daysAgo(days: number): string {
  const day = new Date();
  day.setDate(day.getDate() - days);
  const two = (part: number) => String(part).padStart(2, "0");
  return `${day.getFullYear()}-${two(day.getMonth() + 1)}-${two(day.getDate())}`; // the local day, not the UTC one
}

// No language model guesses the filters. PDFs have no severity and are not searched by text here (Ask does that), so either one
// leaves them out. The page stays mounted while hidden, so the old results show until the next search.
export default function JournalPage({
  visit,
  searchFor,
  deleted,
  onDeleted,
  edits,
  onEdited,
  onAsk,
}: {
  searchFor: { text: string } | null; // words from Ask, searched at once with no filters; "" shows the latest notes
  visit: number; // goes up each time the page is shown (0 = not shown yet): the counts and the dropdown reload
  deleted: ReadonlySet<number>; // deleted on any page: a search that started before a delete can still return one
  onDeleted: (noteId: number) => void;
  edits: number; // notes corrected on any page
  onEdited: () => void;
  onAsk: (text: string) => void; // the words go to the agent's box
}) {
  const [query, setQuery] = useState("");
  const [bodyParts, setBodyParts] = useState<string[]>([]);
  const [bodyPart, setBodyPart] = useState("");
  const [minSeverity, setMinSeverity] = useState(0); // 0 means "any"
  const [dateRange, setDateRange] = useState(""); // "" means any time
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");

  const [found, setFound] = useState<JournalNote[] | null>(null); // null = nothing searched yet
  const notes = found && found.filter((note) => !deleted.has(note.id));
  const [documents, setDocuments] = useState<SavedDocument[]>([]); // every saved document, loaded when the page is shown
  // filters of the search last submitted; null = documents are left out of it
  const [documentFilters, setDocumentFilters] = useState<JournalFilters | null>(null);
  const [documentsError, setDocumentsError] = useState("");
  const [typedSearch, setTypedSearch] = useState(false); // the search shown had text: documents are not searched by text here
  const [loading, setLoading] = useState(false);
  const [searches, setSearches] = useState(0); // each result list starts again at its first rows
  // Two separate errors: a failed dropdown load must not hide or replace the notes.
  const [bodyPartsError, setBodyPartsError] = useState("");
  const [notesError, setNotesError] = useState("");
  const latest = useRef(0); // number of the latest request: an older answer arriving late is ignored
  const latestBodyParts = useRef(0); // the same for the body part list
  const latestDocuments = useRef(0); // the same for the document list
  const loadedBodyParts = useRef(false); // a list loaded once stays shown if a later refresh fails
  const dataVersion = visit === 0 ? 0 : visit + deleted.size + edits; // the counts reload when it changes
  const record = useRecord(dataVersion);
  // The search shown, or null while the latest entries are: "Try again" and an edit run it again.
  const lastSearch = useRef<{ text: string; filters: JournalFilters } | null>(null);

  // Ask for the notes; only the latest request may change the page.
  function load({ text, filters }: { text: string; filters: JournalFilters }, keepRows = false): Promise<void> {
    const thisRequest = ++latest.current;
    return fetchNotes(text, filters)
      .then((answer) => {
        if (thisRequest !== latest.current) return;
        setFound(answer);
        setNotesError("");
        if (!keepRows) setSearches((n) => n + 1);
      })
      .catch((failure: unknown) => {
        if (thisRequest === latest.current) setNotesError(messageFor(failure, "Loading the notes failed. Try again in a moment."));
      })
      .finally(() => {
        if (thisRequest === latest.current) setLoading(false);
      });
  }

  function loadBodyParts() {
    const thisRequest = ++latestBodyParts.current;
    fetchBodyParts()
      .then((parts) => {
        if (thisRequest !== latestBodyParts.current) return;
        setBodyParts(parts);
        loadedBodyParts.current = true;
        setBodyPartsError("");
      })
      .catch((failure: unknown) => {
        if (thisRequest !== latestBodyParts.current) return;
        // after an earlier load the old list stays: say so, instead of "only Any"
        const own = loadedBodyParts.current
          ? "Could not refresh the body parts, so the dropdown may be out of date."
          : 'Could not load the body parts, so the dropdown only has "Any".';
        setBodyPartsError(`${own} ${messageFor(failure, "")}`.trim()); // both: what is missing here, and why
      });
  }

  function loadDocuments() {
    const thisRequest = ++latestDocuments.current;
    fetchDocuments()
      .then((found) => {
        if (thisRequest !== latestDocuments.current) return;
        setDocuments(found);
        setDocumentsError("");
      })
      .catch((failure: unknown) => {
        if (thisRequest === latestDocuments.current) setDocumentsError(`Could not load your documents, so the list shows notes only. ${messageFor(failure, "")}`.trim());
      });
  }

  // Each time the page is shown: reload the dropdown and the documents. The notes wait for a search.
  useEffect(() => {
    if (visit > 0) {
      loadBodyParts();
      loadDocuments();
    }
  }, [visit]);

  const [seen, setSeen] = useState(searchFor);
  if (searchFor !== seen) {
    setSeen(searchFor);
    setQuery(searchFor?.text.slice(0, 1000) ?? "");
    setBodyPart("");
    clearFilters();
    setTypedSearch(Boolean(searchFor?.text));
    setDocumentFilters(null);
    setFound(null);
    setLoading(Boolean(searchFor?.text));
    setNotesError("");
  }
  useEffect(() => {
    if (searchFor === null) return;
    if (!searchFor.text) {
      latest.current++; // a search still on its way must not come back
      lastSearch.current = null;
      return;
    }
    lastSearch.current = { text: searchFor.text.slice(0, 1000), filters: {} };
    void load(lastSearch.current);
  }, [searchFor]);

  // A corrected note may no longer match: run the search shown again, keeping the rows already opened.
  useEffect(() => {
    if (edits === 0) return;
    loadBodyParts();
    if (lastSearch.current) void load(lastSearch.current, true);
  }, [edits]);

  // A deleted note leaves the results and the dropdown.
  function handleDeleted(noteId: number) {
    onDeleted(noteId);
    loadBodyParts();
  }

  // The dropdown lists the body parts of the notes and of the documents.
  const allBodyParts = useMemo(
    () =>
      [...new Set([...bodyParts, ...documents.flatMap((document) => (document.body_part ? [document.body_part.toLowerCase()] : []))])].sort((a, b) =>
        a.localeCompare(b),
      ),
    [bodyParts, documents],
  );

  // A body part that neither a note nor a document has any more can't stay chosen: the dropdown couldn't show it.
  const chosenBodyPart = allBodyParts.includes(bodyPart) ? bodyPart : "";

  // The documents that pass the search last submitted, from the documents as they are now.
  const shownDocuments = useMemo(() => {
    if (documentFilters === null) return [];
    const part = documentFilters.body_part?.toLowerCase();
    return documents.filter(
      (document) =>
        (!part || document.body_part?.toLowerCase().includes(part)) &&
        (!documentFilters.date_from || (document.doc_date !== null && document.doc_date >= documentFilters.date_from)) &&
        (!documentFilters.date_to || (document.doc_date !== null && document.doc_date <= documentFilters.date_to)),
    );
  }, [documents, documentFilters]);

  function clearFilters() {
    setBodyPart("");
    setMinSeverity(0);
    setDateRange("");
    setDateFrom("");
    setDateTo("");
  }

  // Show the notes for what is typed and the filters that are set (only those are sent).
  function showNotes() {
    const filters: JournalFilters = {};
    if (chosenBodyPart) filters.body_part = chosenBodyPart;
    if (minSeverity > 0) filters.min_severity = minSeverity;
    if (dateRange === "own") {
      if (dateFrom) filters.date_from = dateFrom;
      if (dateTo) filters.date_to = dateTo;
    } else if (dateRange) {
      filters.date_from = daysAgo(Number(dateRange));
      filters.date_to = daysAgo(0); // a note can be dated ahead
    }
    const text = query.trim();
    if (!text && Object.keys(filters).length === 0) {
      // nothing to search by: back to the latest notes
      latest.current++;
      lastSearch.current = null;
      setFound(null);
      setDocumentFilters(null);
      setTypedSearch(false);
      setLoading(false);
      setNotesError("");
      return;
    }
    lastSearch.current = { text, filters };
    // Documents pass the body part and the dates; one with no date never passes a date filter. Typed text and a minimum
    // severity leave them out (a PDF has no severity, and its text is searched through Ask).
    const withDocuments = !text && !filters.min_severity;
    setTypedSearch(Boolean(text));
    setDocumentFilters(withDocuments ? filters : null);
    repeatSearch();
  }

  // Run the search last submitted again (Try again).
  function repeatSearch() {
    setLoading(true);
    setNotesError("");
    if (lastSearch.current) void load(lastSearch.current);
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    showNotes();
  }

  return (
    <PageLayout
      title="Search your journal"
      intro="Find a note or PDF by words, body part, pain level or date."
      rail={
        <>
          <RecordCard {...record} />
          <BodyPartsCard
            title="Body parts"
            injuries={[...(record.injuries ?? [])].sort((a, b) => b.note_count - a.note_count)}
            limit={5}
          />
        </>
      }
    >
      <form onSubmit={handleSubmit} className="search">
        <div className="search-top soft-box">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
            <circle cx="11" cy="11" r="7" />
            <path d="M20 20l-3.5-3.5" />
          </svg>
          <input
            type="search"
            aria-label="Words to search for"
            placeholder="Search notes and PDFs"
            value={query}
            maxLength={1000}
            onChange={(event) => setQuery(event.target.value)}
          />
          <SendButton
            label={loading ? "Searching…" : "Search"}
            disabled={loading}
            idle={!query.trim() && !chosenBodyPart && !minSeverity && !dateRange && found === null}
          />
        </div>

        <div className="search-filters">
          <label className="filter">
            Body part
            <span className="drop">
              <select aria-label="Body part" value={chosenBodyPart} onChange={(event) => setBodyPart(event.target.value)}>
                <option value="">Any</option>
                {allBodyParts.map((part) => (
                  <option key={part} value={part}>
                    {sentenceCase(part)}
                  </option>
                ))}
              </select>
            </span>
          </label>

          <label className="filter">
            Date
            <span className="drop">
              <select aria-label="Date" value={dateRange} onChange={(event) => setDateRange(event.target.value)}>
                <option value="">Any time</option>
                {DATE_RANGES.map(([days, words]) => (
                  <option key={days} value={days}>
                    {words}
                  </option>
                ))}
                <option value="own">Custom</option>
              </select>
            </span>
          </label>

          <PainSlider
            label="Lowest pain"
            name="Lowest pain level"
            value={minSeverity}
            words={minSeverity === 0 ? "Any" : `${minSeverity} or more`}
            onChange={setMinSeverity}
          />

          {dateRange === "own" && (
            <>
              <label className="filter">
                From
                <input type="date" value={dateFrom} onChange={(event) => setDateFrom(event.target.value)} />
              </label>
              <label className="filter">
                To
                <input type="date" value={dateTo} onChange={(event) => setDateTo(event.target.value)} />
              </label>
            </>
          )}

          {(chosenBodyPart || minSeverity > 0 || dateRange) && (
            <button type="button" className="clear-filters" onClick={clearFilters}>
              Clear filters
            </button>
          )}
        </div>
      </form>

      {bodyPartsError && <Failed message={bodyPartsError} onRetry={loadBodyParts} />}
      {chosenBodyPart && <p className="result-count">Body part also finds longer names, so knee finds right knee.</p>}
      {notesError && <Failed message={notesError} onRetry={repeatSearch} />}
      {documentsError && <Failed message={documentsError} onRetry={loadDocuments} />}

      {loading && notes === null && <p className="loading">Searching your notes…</p>}
      {visit > 0 && notes === null && !loading && !notesError && (
        <LatestNotes version={visit + edits} documents={documents} deleted={deleted} onDeleted={handleDeleted} onEdited={onEdited} />
      )}
      {notes !== null && notes.length === 0 && shownDocuments.length === 0 && !notesError && (
        <p className="empty">No notes or documents match this search.</p>
      )}
      {notes !== null && (notes.length > 0 || shownDocuments.length > 0) && (
        <>
          <p className="result-count">
            {notes.length} {notes.length === 1 ? "note" : "notes"}
            {found?.length === 50 ? " (the first 50)" : ""}
            {shownDocuments.length > 0 && `, ${shownDocuments.length} ${shownDocuments.length === 1 ? "document" : "documents"}`}
          </p>
          <NoteList key={searches} notes={notes} documents={shownDocuments} step={10} onDeleted={handleDeleted} onEdited={onEdited} />
        </>
      )}
      {notes !== null && !typedSearch && documentFilters === null && documents.length > 0 && (
        <p className="empty">PDFs have no pain level, so they aren't included.</p>
      )}
      {notes !== null && typedSearch && documents.length > 0 && (
        <p className="empty">Documents aren't searched by text here, but the agent can answer about them.</p>
      )}
      {notes !== null && typedSearch && query.trim() && (notes.length === 0 || documents.length > 0) && (
        <button type="button" className="secondary" onClick={() => onAsk(query.trim())}>
          Ask the agent about this
        </button>
      )}
    </PageLayout>
  );
}

import { useEffect, useRef, useState } from "react";
import { fetchNote, type Note } from "../ask-notes/api";
import { documentFileUrl, shortDate } from "../documents/api";
import Fold from "../Fold";
import { messageFor } from "../server-message";
import Failed from "./Failed";
import { fetchHighlights, fetchSummary, type InjurySummary } from "./api";
import { buildSheet, latestPain, SECTIONS, type Area, type Pick, type SectionId, type Source } from "./sheet";
import SummaryIcon from "./SummaryIcon";
import { painClass, sentenceCase } from "./words";
import "./SummaryPage.css";

// The sheet being written, or written. areas are the facts it was made from.
type Written = { areas: Area[]; picks: Pick[]; read: number; writing: boolean; unchecked: boolean; error: string };

const NEWEST_NOTES = 10; // of each area: only these can say how things are now

const named = (injuries: InjurySummary[]) => injuries.filter((injury): injury is Area => injury.body_part !== null);

function title(areas: Area[]): string {
  const names = areas.map((area) => area.body_part);
  const last = names.pop() ?? "";
  return sentenceCase(names.length ? `${names.join(", ")} and ${last}` : last);
}

function dateRange(areas: Area[]): string {
  const dates = areas.flatMap((area) => [area.first_date, area.last_date]).flatMap((date) => date ?? []).sort((a, b) => a.localeCompare(b));
  if (!dates.length) return "No dates recorded";
  const [first, last] = [dates[0], dates[dates.length - 1]];
  return first === last ? shortDate(first) : `${shortDate(first)} to ${shortDate(last)}`;
}

function AreaPicker({ areas, chosen, onToggle }: { areas: Area[]; chosen: string[]; onToggle: (area: string) => void }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    // Closes on the finished click, never on the press: on a phone that would move the button from under the finger.
    const outside = (event: Event) => !box.current?.contains(event.target as Node) && setOpen(false);
    const tabbedOut = (event: FocusEvent) => (event.target as Element).matches(":focus-visible") && outside(event);
    document.addEventListener("click", outside);
    document.addEventListener("focusin", tabbedOut);
    return () => {
      document.removeEventListener("click", outside);
      document.removeEventListener("focusin", tabbedOut);
    };
  }, [open]);

  return (
    <div
      className="sum-picker"
      ref={box}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !open) return;
        setOpen(false);
        box.current?.querySelector("button")?.focus();
      }}
    >
      <button type="button" className="secondary" aria-expanded={open} onClick={() => setOpen(!open)} disabled={!areas.length}>
        <span>{chosen.length ? chosen.map(sentenceCase).join(", ") : "Choose your pain area"}</span>
        <span className="drop-arrow" aria-hidden="true" />
      </button>
      {open && (
        <fieldset className="sum-menu">
          <legend className="visually-hidden">Pain area</legend>
          {areas.map((area) => (
            <label key={area.body_part}>
              <input type="checkbox" checked={chosen.includes(area.body_part)} onChange={() => onToggle(area.body_part)} />
              {sentenceCase(area.body_part)}
            </label>
          ))}
        </fieldset>
      )}
    </div>
  );
}

const HINTS: Record<SectionId, string> = {
  started: "What you were doing",
  where: "In your own words",
  gone: "How the pain changed",
  tried: "Treatments and exercises",
  helped: "With the note each line came from",
  not_helped: "With the note each line came from",
  tests: "From your PDFs",
  medicines: "From your PDFs",
  now: "What you can't do yet",
};

// Before there is a summary: what it will hold.
function Outline() {
  return (
    <section className="card sum-outline">
      <p>What your summary will look like</p>
      {SECTIONS.map(([id, heading]) => (
        <div key={id}>
          <h2>{heading}</h2>
          <p>{HINTS[id]}</p>
        </div>
      ))}
    </section>
  );
}

// The note a source points to, with the quoted words marked. Line breaks in the note do not break the match.
function OpenedNote({ note, quote, onClose }: { note: Note; quote?: string; onClose: () => void }) {
  const box = useRef<HTMLElement>(null);
  const mark = useRef<HTMLElement>(null);
  const words = quote?.split(/\s+/).map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const found = words ? new RegExp(words.join("\\s+")).exec(note.text) : null;
  useEffect(() => {
    if (box.current?.closest(".fold")?.getAnimations().length) return; // still opening: Fold scrolls to it at the end
    (mark.current ?? box.current)?.scrollIntoView({ block: "nearest" });
  }, [note, quote]);
  return (
    <section className="note" ref={box}>
      <h3>
        Note {note.note_date ? shortDate(note.note_date) : ""} {note.body_part ? `· ${sentenceCase(note.body_part)}` : ""}
      </h3>
      <p>
        {found ? (
          <>
            {note.text.slice(0, found.index)}
            <mark ref={mark}>{found[0]}</mark>
            {note.text.slice(found.index + found[0].length)}
          </>
        ) : (
          note.text
        )}
      </p>
      <button type="button" className="secondary" onClick={onClose}>
        Close
      </button>
    </section>
  );
}

// The PDF sections come from code, so "none" is certain there. The others depend on what the AI picked, and it misses things.
function emptyWords(section: SectionId): string {
  if (section === "started") return "no cause was picked up. Check your notes.";
  return section === "tests" || section === "medicines" ? "nothing in your PDFs." : "the AI found nothing here. Check your notes.";
}

const counted = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;

function QuickFacts({ areas }: { areas: Area[] }) {
  return (
    <section className="card sum-facts">
      <h2>Quick facts</h2>
      {areas.map((area) => {
        const { first_date: first, highest_severity: highest } = area;
        const latest = latestPain(area);
        const entries = [area.note_count && counted(area.note_count, "note"), area.documents.length && counted(area.documents.length, "PDF")];
        const facts = [
          ["started", "First recorded", first && shortDate(first), ""],
          ["pain", "Highest pain", highest !== null && `${highest} / 10`, highest !== null ? painClass(highest) : ""],
          ["now", "Latest pain", latest && `${latest.level} / 10 · ${shortDate(latest.date)}`, latest ? painClass(latest.level) : ""],
          ["entries", "Entries", entries.filter(Boolean).join(", "), ""],
        ] as const;
        return (
          <div key={area.body_part}>
            {areas.length > 1 && <h3>{sentenceCase(area.body_part)}</h3>}
            <dl>
              {facts.map(
                ([icon, label, value, tone]) =>
                  value && (
                    <div key={label}>
                      <span className="sum-round">
                        <SummaryIcon name={icon} />
                      </span>
                      <dt>{label}</dt>
                      <dd className={tone}>{value}</dd>
                    </div>
                  ),
              )}
            </dl>
          </div>
        );
      })}
    </section>
  );
}

function Sheet({ written, onRetry }: { written: Written; onRetry: () => void }) {
  const [removed, setRemoved] = useState<string[]>([]); // the last one is undone first
  const [current, setCurrent] = useState(""); // the source chosen last
  const [opened, setOpened] = useState<{ note: Note; quote?: string } | null>(null);
  const [problem, setProblem] = useState("");
  const latest = useRef(0); // the newest note asked for: an older answer arriving late is ignored

  const built = buildSheet(written.areas, written.picks);
  const sheet = SECTIONS.map(([id, heading]) => ({
    id,
    heading,
    lines: built[id].filter((line) => !removed.includes(line.key)),
  }));
  const blank = SECTIONS.filter(([id]) => !built[id].length); // a topic you emptied yourself is not "nothing found"
  const unread = written.writing || written.error !== "";
  // Numbered in the order the sheet first uses them.
  const sources = new Map<string, Source>();
  for (const { lines } of sheet) for (const line of lines) for (const source of line.sources) sources.set(source.key, source);
  const numbers = new Map([...sources.keys()].map((key, index) => [key, index + 1]));

  function show(source: Source) {
    setCurrent(source.key);
    const mine = ++latest.current;
    setProblem("");
    setOpened(null);
    if (source.kind !== "note") return;
    fetchNote(source.noteId)
      .then((note) => mine === latest.current && setOpened({ note, quote: source.quote }))
      .catch((failure: unknown) => mine === latest.current && setProblem(messageFor(failure, "Could not load this note.")));
  }

  const total = written.areas.reduce((sum, area) => sum + area.note_count, 0);

  return (
    <>
      <div className="columns">
        <div className="column">
          {written.writing && (
            <p className="loading" role="status">
              Reading your notes: {written.read} of {total}.
            </p>
          )}
          {written.error && <Failed message={written.error} onRetry={onRetry} />}
          {written.unchecked && <p className="sum-hint">Some of the AI's picks could not be checked against your notes, so they are not shown.</p>}
          {removed.length > 0 && (
            <button type="button" className="secondary sum-undo" onClick={() => setRemoved((all) => all.slice(0, -1))}>
              Undo remove
            </button>
          )}
          <article className="card">
            <header className="sum-title">
              <span className="sum-round">
                <SummaryIcon name="body" />
              </span>
              <div>
                <h2>{title(written.areas)}</h2>
                <p className="sum-hint">{dateRange(written.areas)}</p>
              </div>
            </header>
            {sheet.map(
              ({ id, heading, lines }) =>
                lines.length > 0 && (
                  <section key={id} className={`sum-part ${id}`}>
                    <SummaryIcon name={id} />
                    <div>
                      <h3>{heading}</h3>
                      <ul>
                        {lines.map((line) => (
                          <li key={line.key} className="sum-line">
                            {line.text}
                            <span className="sum-tools">
                              {line.sources.map((source) => (
                                <button type="button" key={source.key} className="sum-mark" aria-label={`Source ${numbers.get(source.key)}`} onClick={() => show(source)}>
                                  {numbers.get(source.key)}
                                </button>
                              ))}
                              <button type="button" className="sum-remove" aria-label={`Remove: ${line.text}`} onClick={() => setRemoved((all) => [...all, line.key])}>
                                ×
                              </button>
                            </span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  </section>
                ),
            )}
            {blank.length > 0 && (
              <section className="sum-part sum-blank">
                <SummaryIcon name="info" />
                <div>
                  <h3>{unread ? "Nothing yet for" : "Nothing found for"}</h3>
                  <ul>
                    {blank.map(([id, heading]) => (
                      <li key={id}>
                        {heading}
                        {!unread && `: ${emptyWords(id)}`}
                      </li>
                    ))}
                  </ul>
                </div>
              </section>
            )}
          </article>
        </div>
        <div className="sum-side">
          <QuickFacts areas={written.areas} />
          <aside className="side card" aria-label="Sources">
            <h2 className="sum-sources-head">
              Sources <span className="pill">{counted(sources.size, "source")}</span>
            </h2>
            <ol className="sources">
              {[...sources.values()].map((source) => {
                const body = (
                  <>
                    <span className="source-number">{numbers.get(source.key)}</span>
                    <span>
                      {source.kind === "note" && source.quote && <q>{source.quote}</q>}
                      <span className="cite-source">
                        {source.kind === "note" ? "Note" : `${source.title} · Open PDF`}, {source.date ? shortDate(source.date) : "no date"}
                      </span>
                    </span>
                  </>
                );
                return (
                  <li key={source.key}>
                    {source.kind === "pdf" ? (
                      <a className="cite" href={documentFileUrl(source.documentId)} target="_blank" rel="noopener noreferrer" aria-current={current === source.key} onClick={() => show(source)}>
                        {body}
                      </a>
                    ) : (
                      <button type="button" className="cite" aria-current={current === source.key} onClick={() => show(source)}>
                        {body}
                      </button>
                    )}
                    {current === source.key && problem && <p className="error">{problem}</p>}
                    <Fold open={current === source.key && opened !== null} reveal>
                      {opened && (
                        <OpenedNote
                          note={opened.note}
                          quote={opened.quote}
                          onClose={() => {
                            setOpened(null);
                            setCurrent("");
                          }}
                        />
                      )}
                    </Fold>
                  </li>
                );
              })}
            </ol>
          </aside>
        </div>
      </div>
    </>
  );
}

// You choose pain areas; the facts come from plain code, and the AI only picks which of your sentences go under which topic.
// `visit` goes up each time the page is shown: the facts reload.
export default function SummaryPage({ visit, edits }: { visit: number; edits: number }) {
  const [injuries, setInjuries] = useState<InjurySummary[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0); // "Try again" adds one
  const [picked, setPicked] = useState<string[]>([]);
  const [written, setWritten] = useState<Written | null>(null);
  const [sheetNumber, setSheetNumber] = useState(0); // a new sheet starts with no removed lines
  const run = useRef(0); // the writing now wanted: an older one stops
  const usedFacts = useRef<Area[]>([]); // the facts the sheet was made from

  // Leaving the app stops the reading: its next request would go out with the next person's session.
  const stop = () => {
    run.current++;
  };
  useEffect(() => stop, []);

  useEffect(() => {
    if (visit === 0) return; // not shown yet
    let current = true;
    fetchSummary()
      .then((found) => {
        if (!current) return;
        setInjuries(found);
        setError("");
        // A note moved, a date fixed or an entry deleted: the sheet no longer matches the journal.
        const same = (area: Area) => JSON.stringify(named(found).find((other) => other.body_part === area.body_part)) === JSON.stringify(area);
        if (!usedFacts.current.every(same)) {
          usedFacts.current = [];
          run.current++;
          setWritten(null);
        }
      })
      .catch((failure: unknown) => {
        if (current) setError(messageFor(failure, "Loading the summary failed. Try again in a moment."));
      });
    return () => {
      current = false;
    };
  }, [visit, edits, attempt]);

  const areas = named(injuries ?? []);
  const chosen = areas.filter((area) => picked.includes(area.body_part));
  const unnamed = injuries?.find((injury) => injury.body_part === null)?.note_count ?? 0;
  const writing = written?.writing ?? false;

  async function write() {
    const mine = ++run.current;
    usedFacts.current = chosen;
    setSheetNumber((n) => n + 1);
    let sheet: Written = { areas: chosen, picks: [], read: 0, writing: true, unchecked: false, error: "" };
    setWritten(sheet);
    try {
      for (const area of chosen) {
        // A few notes at a time, newest first, one request at a time: the one local model is slow.
        for (let skip = 0; skip < area.note_count; ) {
          const result = await fetchHighlights(area.body_part, skip);
          if (mine !== run.current) return;
          if (result.notes_read === 0) break;
          sheet = {
            ...sheet,
            picks: [...sheet.picks, ...result.highlights.map((pick) => ({ ...pick, latest: skip < NEWEST_NOTES }))],
            read: sheet.read + result.notes_read,
            unchecked: sheet.unchecked || result.status === "could_not_check",
          };
          skip += result.notes_read;
          setWritten(sheet);
        }
      }
      setWritten({ ...sheet, writing: false });
    } catch (failure) {
      const error = messageFor(failure, "The highlights could not be made right now. Try again.");
      if (mine === run.current) setWritten({ ...sheet, writing: false, error });
    }
  }

  const toolbar = (
    <div className="sum-toolbar">
      <AreaPicker areas={areas} chosen={chosen.map((area) => area.body_part)} onToggle={(name) => setPicked((all) => (all.includes(name) ? all.filter((other) => other !== name) : [...all, name]))} />
      <button type="button" onClick={write} disabled={!chosen.length || writing}>
        {writing ? "Writing…" : "Write my summary"}
      </button>
    </div>
  );

  return (
    <main className="summary">
      <div className={written ? undefined : "start"}>
        <header className={written ? "page-head" : "page-head start-head"}>
          <h1>Doctor summary</h1>
          {written && (
            <button type="button" className="secondary sum-print" onClick={() => window.print()} disabled={writing}>
              <SummaryIcon name="print" /> Print
            </button>
          )}
          <p>{written ? "Your own sentences, sorted by AI. Each line in the sheet has a numbered source." : "Choose where it hurts, and get one story to show your doctor."}</p>
        </header>
        {toolbar}
        {error && <Failed message={error} onRetry={() => setAttempt((n) => n + 1)} />}
        {!error && injuries === null && visit > 0 && <p className="loading">Loading your journal…</p>}
        {injuries !== null && !areas.length && <p className="empty">No notes or PDFs name a body part yet. Add one with New entry.</p>}
        {unnamed > 0 && (
          <p className="sum-hint sum-left-out">
            {unnamed === 1 ? "1 note names no body part, so it is" : `${unnamed} notes name no body part, so they are`} not in any summary.
          </p>
        )}
        {written ? (
          <Sheet key={sheetNumber} written={written} onRetry={write} />
        ) : (
          <Outline />
        )}
      </div>
    </main>
  );
}

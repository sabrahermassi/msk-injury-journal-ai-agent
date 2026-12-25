import { useState } from "react";
import PageLayout from "../PageLayout";
import { shortDate } from "../documents/api";
import BodyPartsCard from "./BodyPartsCard";
import Failed from "./Failed";
import RecordCard from "./RecordCard";
import Timeline from "./Timeline";
import { useLatestNotes } from "./useLatestNotes";
import { useRecord } from "./useRecord";
import { painClass, sentenceCase } from "./words";
import "./JournalPage.css";

const RECENT = 5;
const BODY_PARTS = 6;
const MONTHS = "January February March April May June July August September October November December".split(" ");

// Hidden only when it stands alone and repeats the row's date, so a sentence about another day is never cut.
function withoutDate(text: string, noteDate: string | null) {
  const found = /^([A-Z][a-z]+) (\d{1,2}), (\d{4})(?:\.\s+|\s+(?=[A-Z]))/.exec(text);
  if (!found || !noteDate) return text;
  const [prefix, month, day, year] = found;
  const written = `${year}-${String(MONTHS.indexOf(month) + 1).padStart(2, "0")}-${day.padStart(2, "0")}`;
  return written === noteDate ? text.slice(prefix.length) : text;
}

// The year is left out for this year's notes, to keep the row short.
function rowDate(isoDate: string) {
  const date = shortDate(isoDate);
  return isoDate.startsWith(`${new Date().getFullYear()}-`) ? date.replace(/,? \d{4}/, "") : date;
}

function greeting(hour: number) {
  if (hour < 12) return "Good morning";
  if (hour < 18) return "Good afternoon";
  return "Good evening";
}

// Mounted only while shown, so every visit loads the newest notes.
export default function TodayPage({ edits, onNewEntry, onViewAll }: { edits: number; onNewEntry: () => void; onViewAll: () => void }) {
  const latest = useLatestNotes(edits); // a correction still on its way when the page opened
  const recent = latest.notes?.slice(0, RECENT) ?? null;
  const record = useRecord(1 + edits);
  const [openId, setOpenId] = useState<number | null>(null); // the row showing its whole note

  const rail = (
    <>
      <RecordCard {...record} />
      <BodyPartsCard title="Body parts" injuries={record.injuries ?? []} limit={BODY_PARTS} />
    </>
  );

  return (
    <PageLayout welcome title={greeting(new Date().getHours())} intro={<span className="warm">Healing isn't linear, but every step counts.</span>} rail={rail}>
      <Timeline edits={edits} />

      <div className="section-top">
        <h2 className="section-title">Latest entries</h2>
        {recent !== null && recent.length > 0 && (
          <button type="button" className="view-all" onClick={onViewAll}>
            View all
          </button>
        )}
      </div>
      {latest.error && <Failed message={latest.error} onRetry={latest.retry} />}
      {recent === null && !latest.error && <p className="loading">Loading your latest entries…</p>}
      {recent !== null && recent.length === 0 && (
        <div className="first-note">
          <p className="empty">No notes yet.</p>
          <button type="button" onClick={onNewEntry}>
            Write your first note
          </button>
        </div>
      )}
      {recent !== null && recent.length > 0 && (
        <ul className="results recent">
          {recent.map((note) => (
            <li key={note.id}>
              <button type="button" aria-expanded={openId === note.id} onClick={() => setOpenId(openId === note.id ? null : note.id)}>
                <span>
                  <span className="part">{sentenceCase(note.body_part ?? "Note")}</span>
                  {note.severity !== null && <span className={`severity ${painClass(note.severity)}`}>Pain {note.severity}/10</span>}
                </span>
                <span className="note-text">{openId === note.id ? note.text : withoutDate(note.text, note.note_date)}</span>
                <span className="when">{note.note_date ? rowDate(note.note_date) : "No date"}</span>
                <span className="chevron" aria-hidden="true">
                  ›
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </PageLayout>
  );
}

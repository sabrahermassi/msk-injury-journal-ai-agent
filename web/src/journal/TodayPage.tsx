import PageLayout from "../PageLayout";
import { shortDate } from "../documents/api";
import BodyPartsCard from "./BodyPartsCard";
import Failed from "./Failed";
import RecordCard from "./RecordCard";
import Timeline from "./Timeline";
import { useLatestNotes } from "./useLatestNotes";
import { useRecord } from "./useRecord";
import "./JournalPage.css";

const RECENT = 5;
const BODY_PARTS = 6;
// Many notes start with their own date; the row already shows it.
const LEADING_DATE =
  /^(January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4}\.?\s+/;

function greeting(hour: number) {
  if (hour < 12) return "Good morning";
  if (hour < 18) return "Good afternoon";
  return "Good evening";
}

// Mounted only while shown, so every visit loads the newest notes.
export default function TodayPage() {
  const latest = useLatestNotes();
  const recent = latest.notes?.slice(0, RECENT) ?? null;
  const record = useRecord(1);

  const rail = (
    <>
      <RecordCard {...record} />
      <BodyPartsCard title="Body parts" injuries={record.injuries ?? []} limit={BODY_PARTS} />
    </>
  );

  return (
    <PageLayout title={greeting(new Date().getHours())} intro="Healing isn't linear, but every step counts. ♡" rail={rail}>
      <Timeline version={1} />

      <h2 className="section-title">Recent activity</h2>
      {latest.error && <Failed message={latest.error} onRetry={latest.retry} />}
      {recent === null && !latest.error && <p className="loading">Loading your latest notes…</p>}
      {recent !== null && recent.length === 0 && <p className="empty">No notes yet. Write your first one with “New entry”.</p>}
      {recent !== null && recent.length > 0 && (
        <ul className="results recent">
          {recent.map((note) => (
            <li key={note.id}>
              <span className="part">{note.body_part ?? "Note"}</span>
              <span className="note-text">{note.note_date ? note.text.replace(LEADING_DATE, "") : note.text}</span>
              <span className="when">{note.note_date ? shortDate(note.note_date) : "No date"}</span>
            </li>
          ))}
        </ul>
      )}
    </PageLayout>
  );
}

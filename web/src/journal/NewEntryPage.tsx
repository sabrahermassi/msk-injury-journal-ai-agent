import { useEffect, useRef, useState } from "react";
import ListCard from "../ListCard";
import PageLayout from "../PageLayout";
import AddNote from "./AddNote";
import Failed from "./Failed";
import NoteList from "./NoteList";
import RecordCard from "./RecordCard";
import { useRecord } from "./useRecord";
import { useLatestNotes } from "./useLatestNotes";
import "./JournalPage.css";

// Project 4.1: New entry. Write a note, check its fields, and see the latest notes below (a few at a time).
// The chart and searching live on the Journal page.
export default function NewEntryPage({ deleted, onDeleted }: { deleted: ReadonlySet<number>; onDeleted: (noteId: number) => void }) {
  const [version, setVersion] = useState(0); // goes up when a note is added or fixed: the list reloads
  const latest = useLatestNotes(version); // a delete reloads too: an older note takes the free place
  const record = useRecord(1 + version + latest.attempt);

  // Put the cursor in the note box when the page opens.
  const opened = useRef(false);
  useEffect(() => {
    if (opened.current) return;
    opened.current = true;
    document.getElementById("new-note")?.focus();
  }, []);

  function handleDeleted(noteId: number) {
    onDeleted(noteId);
    latest.reload();
  }

  const shown = latest.notes && latest.notes.filter((note) => !deleted.has(note.id));

  return (
    <PageLayout
      title="New entry"
      intro="Write how it went today. The body part, severity and date are read for you, and you can fix them."
      rail={
        <>
          <ListCard
            title="What to write"
            items={["Where it hurts, and which side", "How bad, from 1 to 10", "What you were doing", "What helped or made it worse"]}
          />
          <RecordCard {...record} />
        </>
      }
    >

      <AddNote deleted={deleted} onChanged={() => setVersion((v) => v + 1)} />

      <h2 className="section-title">Latest notes</h2>
      {latest.error && <Failed message={latest.error} onRetry={latest.retry} />}
      {latest.notes === null && !latest.error && <p className="loading">Loading your latest notes…</p>}
      {shown !== null && shown.length === 0 && <p className="empty">No notes yet. Write your first one above.</p>}
      {shown !== null && shown.length > 0 && <NoteList key={version} notes={shown} step={5} onDeleted={handleDeleted} />}
    </PageLayout>
  );
}

import { useEffect, useState } from "react";
import ListCard from "../ListCard";
import PdfUpload from "../documents/PdfUpload";
import SavedDocuments from "../documents/SavedDocuments";
import type { useUploads } from "../documents/useUploads";
import PageLayout from "../PageLayout";
import AddNote from "./AddNote";
import Failed from "./Failed";
import NoteList from "./NoteList";
import RecordCard from "./RecordCard";
import { useRecord } from "./useRecord";
import { useLatestNotes } from "./useLatestNotes";
import "./JournalPage.css";

export type EntryKind = "note" | "pdf";

// New entry: write a note or upload a PDF. Both stay mounted while hidden, so nothing half-typed is lost.
export default function NewEntryPage({
  visit,
  kind,
  onKind,
  uploads,
  deleted,
  onDeleted,
  edits,
  onEdited,
}: {
  visit: number; // goes up each time the page is shown: the lists and counts reload
  kind: EntryKind;
  onKind: (kind: EntryKind) => void;
  uploads: ReturnType<typeof useUploads>;
  deleted: ReadonlySet<number>;
  onDeleted: (noteId: number) => void;
  edits: number;
  onEdited: () => void;
}) {
  const [listEdit, setListEdit] = useState<{ id: number } | null>(null); // the note last corrected in the list below
  const [version, setVersion] = useState(0); // goes up when a note is added or fixed: the list reloads
  const [pdfChanges, setPdfChanges] = useState(0); // goes up when a PDF is corrected or deleted: the counts reload
  const latest = useLatestNotes(version + visit + edits); // a delete reloads too: an older note takes the free place
  const record = useRecord(visit + version + edits + latest.attempt + uploads.finished + pdfChanges);

  // The saved PDFs load the first time they are asked for.
  const [pdfOpened, setPdfOpened] = useState(false);
  if (kind === "pdf" && !pdfOpened) setPdfOpened(true);

  // Put the cursor in the note box each time the page is shown.
  useEffect(() => {
    document.getElementById("new-note")?.focus();
  }, [visit]);

  function handleDeleted(noteId: number) {
    onDeleted(noteId);
    latest.reload();
  }

  const shown = latest.notes && latest.notes.filter((note) => !deleted.has(note.id));

  return (
    <PageLayout
      title="New entry"
      intro={
        kind === "note"
          ? "Write how it went. You can fix the body part, pain level and date after saving."
          : "Reports, letters or lab results. A scan without selectable text can't be read."
      }
      rail={
        <>
          {kind === "note" ? (
            <ListCard
              title="What to write"
              items={["Where it hurts, and which side", "How bad, from 1 to 10", "What you were doing", "What helped or made it worse"]}
            />
          ) : (
            <ListCard title="Good to upload" items={["Scan and MRI reports", "Doctor and physio letters", "Lab results", "Discharge notes"]} />
          )}
          <RecordCard {...record} />
        </>
      }
    >
      <div className="entry-kinds">
        {(["note", "pdf"] as const).map((option) => (
          <button key={option} type="button" className="secondary" aria-pressed={kind === option} onClick={() => onKind(option)}>
            {option === "note" ? "Write a note" : "Upload a PDF"}
          </button>
        ))}
      </div>

      {pdfOpened && (
        <div hidden={kind !== "pdf"}>
          <PdfUpload {...uploads} />
          <SavedDocuments uploaded={uploads.finished + visit} onChanged={() => setPdfChanges((n) => n + 1)} />
        </div>
      )}
      <div hidden={kind !== "note"}>
        <AddNote deleted={deleted} listEdit={listEdit} onEdited={onEdited} onChanged={() => setVersion((v) => v + 1)} />

        <h2 className="section-title">Latest entries</h2>
        {latest.error && <Failed message={latest.error} onRetry={latest.retry} />}
        {latest.notes === null && !latest.error && <p className="loading">Loading your latest entries…</p>}
        {shown !== null && shown.length === 0 && <p className="empty">No notes yet. Write your first one above.</p>}
        {shown !== null && shown.length > 0 && (
          <NoteList
            key={version}
            notes={shown}
            step={5}
            onDeleted={handleDeleted}
            onEdited={(noteId) => {
              setListEdit({ id: noteId });
              onEdited();
            }}
          />
        )}
      </div>
    </PageLayout>
  );
}

import type { SavedDocument } from "../documents/api";
import Failed from "./Failed";
import NoteList from "./NoteList";
import { useLatestNotes } from "./useLatestNotes";

// What Search shows before a search: the newest notes and every PDF.
export default function LatestNotes({
  version,
  documents,
  deleted,
  onDeleted,
  onEdited,
}: {
  version: number; // goes up when Search is shown or a note is corrected: the notes reload
  documents: SavedDocument[];
  deleted: ReadonlySet<number>;
  onDeleted: (noteId: number) => void;
  onEdited: () => void;
}) {
  const latest = useLatestNotes(version);
  const notes = latest.notes?.filter((note) => !deleted.has(note.id));

  return (
    <>
      {latest.error && <Failed message={latest.error} onRetry={latest.retry} />}
      {!notes && !latest.error && <p className="loading">Loading your latest notes…</p>}
      {notes && notes.length === 0 && documents.length === 0 && <p className="empty">No entries yet. Add one with New entry.</p>}
      {notes && (notes.length > 0 || documents.length > 0) && (
        <>
          <h2 className="section-title">Your latest entries</h2>
          {latest.notes?.length === 50 && <p className="result-count">The newest 50 notes. Search to find older ones.</p>}
          <NoteList
            notes={notes}
            documents={documents}
            step={10}
            onEdited={onEdited}
            onDeleted={(noteId) => {
              onDeleted(noteId);
              latest.reload();
            }}
          />
        </>
      )}
    </>
  );
}

import { useState } from "react";
import DeleteButton from "../DeleteButton";
import { documentFileUrl, shortDate, type SavedDocument } from "../documents/api";
import type { JournalNote } from "./api";

type Entry = { kind: "note"; note: JournalNote } | { kind: "document"; document: SavedDocument };

const dateOf = (entry: Entry) => (entry.kind === "note" ? entry.note.note_date : entry.document.doc_date);

// Newest first, no date last. Array.sort is stable, so entries with the same date keep their order.
function byDate(a: Entry, b: Entry): number {
  const first = dateOf(a);
  const second = dateOf(b);
  if (first === second) return 0;
  if (first === null) return 1;
  if (second === null) return -1;
  return second.localeCompare(first);
}

// Project 4.1: notes as rows (date, body part, text, severity). Project 4.2: documents (PDFs) in the same list, by date.
// Only `step` rows at first; "Show more" adds the next ones, so a long journal never fills the page.
// With no documents the notes keep the order they came in (a typed search puts the best match first).
// A note has a Delete button; a PDF is deleted on the Documents page.
export default function NoteList({
  notes,
  documents = [],
  step,
  onDeleted,
}: {
  notes: JournalNote[];
  documents?: SavedDocument[];
  step: number;
  onDeleted: (noteId: number) => void;
}) {
  const [shown, setShown] = useState(step);
  const entries: Entry[] = [
    ...notes.map((note): Entry => ({ kind: "note", note })),
    ...documents.map((document): Entry => ({ kind: "document", document })),
  ];
  if (documents.length > 0) entries.sort(byDate);
  const visible = entries.slice(0, shown);
  return (
    <>
      <ul className="results">
        {visible.map((entry) =>
          entry.kind === "note" ? (
            <li key={`note-${entry.note.id}`}>
              <span className="when">{entry.note.note_date ? shortDate(entry.note.note_date) : "No date"}</span>
              <div className="what">
                <span className="part">{entry.note.body_part ?? "Body part unknown"}</span>
                <p className="note-text">{entry.note.text}</p>
              </div>
              <div className="tags">
                <span className="pill">{entry.note.severity === null ? "severity ?" : `${entry.note.severity} / 10`}</span>
                {entry.note.score !== null && (
                  <span className="score" title="How well the note matches the text typed (higher = closer)">
                    {entry.note.score.toFixed(1)}
                  </span>
                )}
                <DeleteButton url={`/api/notes/${entry.note.id}`} what="note" onDeleted={() => onDeleted(entry.note.id)} />
              </div>
            </li>
          ) : (
            <li key={`document-${entry.document.id}`}>
              <span className="when">{entry.document.doc_date ? shortDate(entry.document.doc_date) : "No date"}</span>
              <div className="what">
                <span className="part">{entry.document.body_part ?? "Body part unknown"}</span>
                <p className="note-text">{entry.document.diagnosis ?? entry.document.title}</p>
                <p className="doc-line">
                  {[entry.document.doctor, entry.document.clinic, entry.document.title].filter(Boolean).join(" · ")}
                </p>
              </div>
              <div className="tags">
                <span className="pill">PDF</span>
                <a className="open-pdf" href={documentFileUrl(entry.document.id)} target="_blank" rel="noopener noreferrer">
                  Open
                </a>
              </div>
            </li>
          ),
        )}
      </ul>
      {entries.length > shown && (
        <button type="button" className="secondary show-more" onClick={() => setShown((n) => n + step)}>
          Show more ({entries.length - shown} left)
        </button>
      )}
    </>
  );
}

import { useRef, useState } from "react";
import { DeleteQuestion } from "../DeleteButton";
import Fold from "../Fold";
import { documentFileUrl, shortDate, type SavedDocument } from "../documents/api";
import type { JournalNote } from "./api";
import CheckFields from "./CheckFields";
import { painClass, sentenceCase } from "./words";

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

// One note. Its edit fields or its delete question open below it, never both, so the two buttons stay where they are.
function NoteRow({ note, onEditing, onDeleted, onEdited }: { note: JournalNote; onEditing: (editing: boolean) => void; onDeleted: () => void; onEdited: () => void }) {
  const [open, setOpened] = useState<"edit" | "delete" | null>(null);
  const setOpen = (next: "edit" | "delete" | null) => {
    setOpened(next);
    onEditing(next === "edit");
  };
  const [deleting, setDeleting] = useState(false);
  const [lost, setLost] = useState(""); // why a save failed after its form was closed
  const deleteButton = useRef<HTMLButtonElement>(null);
  return (
    <li>
      <span className="when">{note.note_date ? shortDate(note.note_date) : "No date"}</span>
      <div className="what">
        <span className="part">{sentenceCase(note.body_part ?? "Body part unknown")}</span>
        <p className="note-text">{note.text}</p>
      </div>
      <div className="tags">
        <span className={note.severity === null ? "pill" : `pill ${painClass(note.severity)}`}>{note.severity === null ? "No pain level" : `${note.severity} / 10`}</span>
        <button
          type="button"
          className="secondary"
          disabled={deleting}
          aria-expanded={open === "edit"}
          onClick={() => {
            setLost("");
            setOpen(open === "edit" ? null : "edit");
          }}
        >
          Edit details
        </button>
        <button
          ref={deleteButton}
          type="button"
          className="secondary delete-open"
          disabled={deleting}
          aria-label="Delete this note"
          aria-expanded={open === "delete"}
          onClick={() => setOpen("delete")}
        >
          Delete
        </button>
      </div>
      <Fold open={open === "edit"}>
        <CheckFields noteId={note.id} initial={note} onSkip={() => setOpen(null)} onSaved={onEdited} onFixed={() => setOpen(null)} onLost={setLost} />
      </Fold>
      {lost && (
        <p className="error" role="alert">
          Your changes were not saved. {lost}
        </p>
      )}
      <Fold open={open === "delete"} reveal>
        <DeleteQuestion
          url={`/api/notes/${note.id}`}
          what="note"
          onDeleted={onDeleted}
          onBusy={setDeleting}
          onCancel={() => {
            setOpen(null);
            deleteButton.current?.focus();
          }}
        />
      </Fold>
    </li>
  );
}

// Only `step` rows at first, so a long journal never fills the page. With no documents the notes keep the order they came in:
// a typed search puts the best match first.
export default function NoteList({
  notes,
  documents = [],
  step,
  onDeleted,
  onEdited,
}: {
  notes: JournalNote[];
  documents?: SavedDocument[];
  step: number;
  onDeleted: (noteId: number) => void;
  onEdited: (noteId: number) => void;
}) {
  const [shown, setShown] = useState(step);
  const [editing, setEditing] = useState<ReadonlySet<number>>(new Set()); // a newer note must not push an open form out of view
  const entries: Entry[] = [
    ...notes.map((note): Entry => ({ kind: "note", note })),
    ...documents.map((document): Entry => ({ kind: "document", document })),
  ];
  if (documents.length > 0) entries.sort(byDate);
  const visible = entries.filter((entry, at) => at < shown || (entry.kind === "note" && editing.has(entry.note.id)));
  return (
    <>
      <ul className="results">
        {visible.map((entry) =>
          entry.kind === "note" ? (
            <NoteRow
              key={`note-${entry.note.id}`}
              note={entry.note}
              onEditing={(open) =>
                setEditing((ids) => {
                  const next = new Set(ids);
                  if (open) next.add(entry.note.id);
                  else next.delete(entry.note.id);
                  return next;
                })
              }
              onDeleted={() => onDeleted(entry.note.id)}
              onEdited={() => onEdited(entry.note.id)}
            />
          ) : (
            <li key={`document-${entry.document.id}`}>
              <span className="when">{entry.document.doc_date ? shortDate(entry.document.doc_date) : "No date"}</span>
              <div className="what">
                <span className="part">{sentenceCase(entry.document.body_part ?? "Body part unknown")}</span>
                <p className="note-text">{entry.document.diagnosis ?? entry.document.title}</p>
                <p className="doc-line">
                  {[entry.document.doctor, entry.document.clinic, entry.document.title].filter(Boolean).join(" · ")}
                </p>
              </div>
              <div className="tags">
                <span className="pill">PDF</span>
                <a className="open-pdf" href={documentFileUrl(entry.document.id)} target="_blank" rel="noopener noreferrer">
                  Open PDF
                </a>
              </div>
            </li>
          ),
        )}
      </ul>
      {entries.length > visible.length && (
        <button type="button" className="secondary show-more" onClick={() => setShown((n) => n + step)}>
          Show more ({entries.length - visible.length} left)
        </button>
      )}
    </>
  );
}

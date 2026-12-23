import { useEffect, useRef, useState } from "react";
import AddNote from "./AddNote";
import Failed from "./Failed";
import NoteList from "./NoteList";
import { fetchNotes, type JournalNote } from "./api";
import { messageFor } from "../server-message";
import "./JournalPage.css";

// Project 4.1: New entry. Write a note, check its fields, and see the latest notes below (a few at a time).
// The chart and searching live on the Journal page.
export default function NewEntryPage() {
  const [version, setVersion] = useState(0); // goes up when a note is added or fixed: the list reloads
  const [recent, setRecent] = useState<JournalNote[] | null>(null);
  const [deleted, setDeleted] = useState<ReadonlySet<number>>(new Set()); // ids of the notes deleted here
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0); // "Try again" adds one, and so does a delete: an older note takes the free place

  useEffect(() => {
    let current = true; // false once a newer request started: a late, older answer is ignored
    fetchNotes("", {})
      .then((found) => {
        if (!current) return;
        setRecent(found);
        setError("");
      })
      .catch((failure: unknown) => {
        if (current) setError(messageFor(failure, "Could not load your latest notes. Are all 3 services running?"));
      });
    return () => {
      current = false;
    };
  }, [version, attempt]);

  // Put the cursor in the note box when the page opens.
  const opened = useRef(false);
  useEffect(() => {
    if (opened.current) return;
    opened.current = true;
    document.getElementById("new-note")?.focus();
  }, []);

  function handleDeleted(noteId: number) {
    setDeleted((all) => new Set(all).add(noteId));
    setAttempt((n) => n + 1);
  }

  const shown = recent && recent.filter((note) => !deleted.has(note.id));

  return (
    <main>
      <header className="page-head">
        <h1>New entry</h1>
        <p>Write how it went today. The body part, severity and date are read for you, and you can fix them.</p>
      </header>

      <AddNote deleted={deleted} onChanged={() => setVersion((v) => v + 1)} />

      <h2 className="section-title">Latest notes</h2>
      {error && (
        <Failed
          message={error}
          onRetry={() => {
            setError("");
            setAttempt((n) => n + 1);
          }}
        />
      )}
      {recent === null && !error && <p className="loading">Loading your latest notes…</p>}
      {shown !== null && shown.length === 0 && <p className="empty">No notes yet. Write your first one above.</p>}
      {shown !== null && shown.length > 0 && <NoteList key={version} notes={shown} step={5} onDeleted={handleDeleted} />}
    </main>
  );
}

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
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0); // "Try again" adds one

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

  return (
    <main>
      <header className="page-head">
        <h1>New entry</h1>
        <p>Write how it went today. The body part, severity and date are read for you, and you can fix them.</p>
      </header>

      <AddNote onChanged={() => setVersion((v) => v + 1)} />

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
      {recent !== null && recent.length === 0 && <p className="empty">No notes yet. Write your first one above.</p>}
      {recent !== null && recent.length > 0 && <NoteList key={version} notes={recent} step={5} />}
    </main>
  );
}

import { useEffect, useRef, useState } from "react";
import Failed from "../journal/Failed";
import DocumentCard from "./DocumentCard";
import { fetchDocuments, type SavedDocument } from "./api";
import { messageFor } from "../server-message";
import "./UploadPage.css";

// `uploaded` goes up as each upload ends and on each visit: the list reloads. `onChanged` reports a fixed or deleted PDF.
export default function SavedDocuments({ uploaded, onChanged }: { uploaded: number; onChanged: () => void }) {
  const [documents, setDocuments] = useState<SavedDocument[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0); // "Try again" adds one
  const fixes = useRef(0); // goes up with each saved correction and each delete: a list asked for before it is out of date

  useEffect(() => {
    let current = true; // false once a newer request started: a late, older answer is ignored
    const askedAt = fixes.current;
    fetchDocuments()
      .then((found) => {
        if (!current) return;
        if (fixes.current !== askedAt) {
          setAttempt((n) => n + 1); // a correction or a delete was saved while this list was on its way: ask again, never show it
          return;
        }
        setDocuments(found);
        setError("");
      })
      .catch((failure: unknown) => {
        if (current) setError(messageFor(failure, "Could not load your documents. Are all 3 services running?"));
      });
    return () => {
      current = false;
    };
  }, [uploaded, attempt]);

  return (
    <>
      <h2 className="section-title">Your documents</h2>
      {error && (
        <Failed
          message={error}
          onRetry={() => {
            setError("");
            setAttempt((n) => n + 1);
          }}
        />
      )}
      {documents === null && !error && <p className="loading">Loading your documents…</p>}
      {documents !== null && documents.length === 0 && <p className="empty">No documents yet.</p>}
      {documents !== null && documents.length > 0 && (
        <ul className="doc-list">
          {documents.map((document) => (
            <DocumentCard
              key={document.id}
              document={document}
              onChanged={(fixed) => {
                fixes.current += 1;
                onChanged();
                setDocuments((all) => all && all.map((doc) => (doc.id === fixed.id ? fixed : doc)));
              }}
              onDeleted={() => {
                fixes.current += 1;
                onChanged();
                setDocuments((all) => all && all.filter((doc) => doc.id !== document.id));
              }}
            />
          ))}
        </ul>
      )}
    </>
  );
}

import { useEffect, useRef, useState } from "react";
import ListCard from "../ListCard";
import PageLayout from "../PageLayout";
import Failed from "../journal/Failed";
import DocumentCard from "./DocumentCard";
import { fetchDocuments, uploadDocument, UploadFailed, type SavedDocument, type UploadResult } from "./api";
import { messageFor } from "../server-message";
import "./UploadPage.css";

type Status = "waiting" | "reading" | "saved" | "already" | "refused" | "unsure";
type Upload = { key: number; name: string; status: Status; message: string };

const LABELS: Record<Status, string> = {
  waiting: "Waiting",
  reading: "Reading this PDF… it can take up to 2 minutes",
  saved: "Saved",
  already: "Already saved",
  refused: "Not saved",
  unsure: "Check your documents", // the wait ran out: the PDF may still finish saving
};

// What to tell the user about a PDF that was read. A page with no text (a scan) is saved but can't be searched.
function blankPagesNote(pages: number[]): string {
  if (pages.length === 0) return "";
  return ` ${pages.length === 1 ? `Page ${pages[0]} has` : `Pages ${pages.join(", ")} have`} no text, so ${pages.length === 1 ? "it is" : "they are"} not searchable.`;
}

function resultMessage(result: UploadResult): string {
  const first = result.created ? `${result.chunks} sections made searchable.` : "This file was saved before.";
  return first + blankPagesNote(result.blank_pages);
}

// Stays mounted while hidden, so an upload still running is not lost when you switch pages.
// `visit` goes up each time the page is shown: the list of documents reloads.
export default function UploadPage({ visit }: { visit: number }) {
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [documents, setDocuments] = useState<SavedDocument[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0); // "Try again" adds one
  const busy = uploads.some((upload) => upload.status === "waiting" || upload.status === "reading");
  const nextKey = useRef(0);
  const fixes = useRef(0); // goes up with each saved correction and each delete: a list asked for before it is out of date

  const deleted = useRef(new Set<number>()); // ids: an upload of a saved PDF can answer after its delete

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
  }, [visit, attempt]);

  function change(key: number, change: Partial<Upload>) {
    setUploads((all) => all.map((upload) => (upload.key === key ? { ...upload, ...change } : upload)));
  }

  // One file at a time: the AI service reads one PDF with the one local model.
  async function uploadAll(files: File[]) {
    const added = files.map((file) => ({ key: nextKey.current++, file }));
    setUploads((all) => [...added.map(({ key, file }) => ({ key, name: file.name, status: "waiting" as Status, message: "" })), ...all]);
    for (const { key, file } of added) {
      change(key, { status: "reading" });
      try {
        const result = await uploadDocument(file);
        change(key, { status: result.created ? "saved" : "already", message: resultMessage(result) });
        fixes.current += 1; // a list asked for before this upload finished is older than it: it is asked again, never shown
        setDocuments((all) => (all && !deleted.current.has(result.document.id) && !all.some((doc) => doc.id === result.document.id) ? [result.document, ...all] : all));
      } catch (failure) {
        const unsure = failure instanceof UploadFailed && failure.uncertain;
        change(key, { status: unsure ? "unsure" : "refused", message: failure instanceof UploadFailed ? failure.message : "Uploading failed. Are all 3 services running?" });
      }
    }
    setAttempt((n) => n + 1); // the list from the server is in its own order (newest date first)
  }

  return (
    <PageLayout
      title="Documents"
      intro={`Upload medical PDFs: reports, letters, lab results. Each one is read, and you can ask about it on the "Ask your journal" page. Only PDFs with selectable text work: a scan can't be read.`}
      rail={<ListCard title="Good to upload" items={["Scan and MRI reports", "Doctor and physio letters", "Lab results", "Discharge notes"]} />}
    >

      <section className="upload-card">
        <label className={busy ? "file-pick busy" : "file-pick"}>
          <input
            className="file-input"
            type="file"
            accept="application/pdf,.pdf"
            multiple
            disabled={busy}
            onChange={(event) => {
              const files = Array.from(event.target.files ?? []);
              event.target.value = ""; // the same file can be chosen again
              if (files.length > 0) void uploadAll(files);
            }}
          />
          <span className="file-pick-button">{busy ? "Reading…" : "Choose PDFs"}</span>
          <span className="file-pick-hint">Up to 10 MB and 50 pages each</span>
        </label>

        {uploads.length > 0 && (
          <ul className="upload-status" aria-live="polite">
            {uploads.map((upload) => (
              <li key={upload.key} className={`upload-${upload.status}`}>
                <span className="upload-name">{upload.name}</span>
                <span className="upload-state">{LABELS[upload.status]}</span>
                {upload.message && (
                  <span className={upload.status === "refused" ? "upload-message error" : "upload-message"}>{upload.message}</span>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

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
      {documents !== null && documents.length === 0 && <p className="empty">No documents yet. Choose a PDF above.</p>}
      {documents !== null && documents.length > 0 && (
        <ul className="doc-list">
          {documents.map((document) => (
            <DocumentCard
              key={document.id}
              document={document}
              onChanged={(fixed) => {
                fixes.current += 1;
                setDocuments((all) => all && all.map((doc) => (doc.id === fixed.id ? fixed : doc)));
              }}
              onDeleted={() => {
                deleted.current.add(document.id);
                fixes.current += 1;
                setDocuments((all) => all && all.filter((doc) => doc.id !== document.id));
              }}
            />
          ))}
        </ul>
      )}
    </PageLayout>
  );
}

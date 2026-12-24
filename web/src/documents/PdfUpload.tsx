import type { Status, useUploads } from "./useUploads";
import "./UploadPage.css";

const LABELS: Record<Status, string> = {
  waiting: "Waiting",
  reading: "Reading this PDF… it can take up to 2 minutes",
  saved: "Saved",
  already: "Already saved",
  refused: "Not saved",
  unsure: "Check your documents", // the wait ran out: the PDF may still finish saving
};

export default function PdfUpload({ uploads, busy, uploadAll }: ReturnType<typeof useUploads>) {
  return (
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
  );
}

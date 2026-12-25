import { useState, type FormEvent } from "react";
import { DOC_TYPE_LABELS, documentFileUrl, fixDocumentFields, FixRefused, shortDate, type DocType, type SavedDocument } from "./api";
import DeleteButton from "../DeleteButton";
import Fold from "../Fold";
import { messageFor } from "../server-message";

// One saved document: what was read from it, a link that opens the PDF, and the 8 fields to fix.
// A wrong field otherwise ends up silently in Search's filters, like a note's fields.
export default function DocumentCard({
  document,
  onChanged,
  onDeleted,
}: {
  document: SavedDocument;
  onChanged: (fixed: SavedDocument) => void;
  onDeleted: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  // The fields as the form shows them (strings: "" = unknown).
  const [form, setForm] = useState(() => toForm(document));

  function change(field: keyof Form, value: string) {
    setForm((current) => ({ ...current, [field]: value }));
  }

  function handleSave(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError("");
    fixDocumentFields(document.id, fromForm(form))
      .then((fixed) => {
        onChanged(fixed);
        setForm(toForm(fixed));
        setEditing(false);
      })
      .catch((failure: unknown) => setError(failure instanceof FixRefused ? failure.message : messageFor(failure, "Saving the fixes failed. Try again in a moment.")))
      .finally(() => setSaving(false));
  }

  function startEditing() {
    setForm(toForm(document));
    setError("");
    setEditing(true);
  }

  return (
    <li className="doc-card">
      <DeleteButton url={`/api/documents/${document.id}`} what="PDF" onDeleted={onDeleted}>
        {(remove, question) => (
          <>
            <div className="doc-head">
              <div>
                <h3>{document.title}</h3>
                <p className="doc-meta">
                  {[
                    document.doc_type ? DOC_TYPE_LABELS[document.doc_type] : null,
                    document.doc_date ? shortDate(document.doc_date) : "No date",
                    `${document.page_count} ${document.page_count === 1 ? "page" : "pages"}`,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              </div>
              <div className="doc-actions">
                <a className="button-link" href={documentFileUrl(document.id)} target="_blank" rel="noopener noreferrer">
                  Open PDF
                </a>
                <button
                  type="button"
                  className="secondary"
                  disabled={saving}
                  aria-expanded={editing}
                  onClick={() => (editing ? setEditing(false) : startEditing())}
                >
                  Edit details
                </button>
                {remove}
              </div>
            </div>
            {question}
          </>
        )}
      </DeleteButton>

      <Fold open={!editing}>
        <dl className="doc-fields">
          {FIELDS.map(([key, label]) => (
            <div key={key}>
              <dt>{label}</dt>
              <dd>{display(document, key)}</dd>
            </div>
          ))}
        </dl>
      </Fold>
      <Fold open={editing}>
        <form className="doc-form" onSubmit={handleSave}>
          <label>
            Date
            <input type="date" value={form.doc_date} disabled={saving} onChange={(e) => change("doc_date", e.target.value)} />
          </label>
          <label>
            Type
            <span className="drop">
              <select value={form.doc_type} disabled={saving} onChange={(e) => change("doc_type", e.target.value)}>
                <option value="">Unknown</option>
                {(Object.keys(DOC_TYPE_LABELS) as DocType[]).map((type) => (
                  <option key={type} value={type}>
                    {DOC_TYPE_LABELS[type]}
                  </option>
                ))}
              </select>
            </span>
          </label>
          {SHORT_FIELDS.map(([key, label]) => (
            <label key={key}>
              {label}
              <input type="text" maxLength={200} value={form[key]} disabled={saving} onChange={(e) => change(key, e.target.value)} />
            </label>
          ))}
          {LONG_FIELDS.map(([key, label]) => (
            <label key={key} className="wide">
              {label}
              <textarea rows={2} maxLength={2000} value={form[key]} disabled={saving} onChange={(e) => change(key, e.target.value)} />
            </label>
          ))}
          <div className="doc-buttons wide">
            <button type="submit" disabled={saving}>
              {saving ? "Saving…" : "Save fixes"}
            </button>
            <button type="button" className="secondary" disabled={saving} onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
          {error && (
            <p className="error wide" role="alert">
              {error}
            </p>
          )}
        </form>
      </Fold>
    </li>
  );
}

type Form = { [K in keyof Omit<SavedDocument, "id" | "title" | "page_count">]: string };

const SHORT_FIELDS: [keyof Form, string][] = [
  ["doctor", "Doctor"],
  ["clinic", "Clinic"],
  ["body_part", "Body part"],
];
const LONG_FIELDS: [keyof Form, string][] = [
  ["diagnosis", "Diagnosis"],
  ["medications", "Medications (one per line)"],
  ["follow_ups", "Follow-ups (one per line)"],
];
const FIELDS: [keyof Form, string][] = [["doctor", "Doctor"], ["clinic", "Clinic"], ["body_part", "Body part"], ["diagnosis", "Diagnosis"], ["medications", "Medications"], ["follow_ups", "Follow-ups"]];

function toForm(document: SavedDocument): Form {
  return {
    doc_date: document.doc_date ?? "",
    doctor: document.doctor ?? "",
    clinic: document.clinic ?? "",
    diagnosis: document.diagnosis ?? "",
    medications: document.medications ?? "",
    follow_ups: document.follow_ups ?? "",
    body_part: document.body_part ?? "",
    doc_type: document.doc_type ?? "",
  };
}

// Blank means unknown (null); doc_type is one of three words or null.
function fromForm(form: Form) {
  const text = (value: string) => value.trim() || null;
  return {
    doc_date: form.doc_date || null,
    doctor: text(form.doctor),
    clinic: text(form.clinic),
    diagnosis: text(form.diagnosis),
    medications: text(form.medications),
    follow_ups: text(form.follow_ups),
    body_part: text(form.body_part),
    doc_type: (form.doc_type || null) as DocType | null,
  };
}

function display(document: SavedDocument, key: keyof Form): string {
  const value = document[key];
  return value ? String(value) : "Not in the PDF";
}

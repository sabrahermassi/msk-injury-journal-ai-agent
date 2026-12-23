import { useRef, useState, type FormEvent } from "react";
import { fetchNote } from "../ask-notes/api";
import { fixFields, saveNote, type NoteFields } from "./api";
import { messageFor } from "../server-message";
import Failed from "./Failed";

// Project 4.1: type a new note and save it. The fields the model read are shown to confirm or fix,
// because a wrong field otherwise ends up silently in the filters, counts and timeline.
// `deleted`: a note deleted from the list below has no fields left to fix, so its form closes.
export default function AddNote({ deleted, onChanged }: { deleted: ReadonlySet<number>; onChanged: () => void }) {
  const [text, setText] = useState("");
  const [saving, setSaving] = useState(false); // the note is being saved: the box is locked
  const [fixing, setFixing] = useState(false); // the fixes are being saved: the fields are locked
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  // The note just saved. Its fields load separately: a failed load must not look like a failed save.
  const [lastSaved, setSaved] = useState<{ id: number; created: boolean } | null>(null);
  const saved = lastSaved !== null && deleted.has(lastSaved.id) ? null : lastSaved;
  const active = useRef(0); // id of the newest saved note: a late answer about an older one is ignored
  const [fieldsLoaded, setFieldsLoaded] = useState(false);
  const [fieldsError, setFieldsError] = useState("");
  // The fields as the form shows them (strings: "" = unknown).
  const [bodyPart, setBodyPart] = useState("");
  const [severity, setSeverity] = useState("");
  const [noteDate, setNoteDate] = useState("");

  function loadFields(id: number) {
    setFieldsError("");
    fetchNote(id)
      .then((note) => {
        if (active.current !== id) return;
        setBodyPart(note.body_part ?? "");
        setSeverity(note.severity === null ? "" : String(note.severity));
        setNoteDate(note.note_date ?? "");
        setFieldsLoaded(true);
      })
      .catch((failure: unknown) => {
        if (active.current === id) setFieldsError(`The note is saved, but the fields it read couldn't be loaded. ${messageFor(failure, "")}`.trim());
      });
  }

  function handleSave(event: FormEvent) {
    event.preventDefault();
    if (saved !== null) return; // confirm or fix the last note first: its edits are never thrown away
    setSaving(true);
    setError("");
    setMessage("");
    saveNote(text)
      .then((result) => {
        setText(""); // the box was locked while saving, so this is exactly the text that was saved
        active.current = result.note_id;
        setSaved({ id: result.note_id, created: result.created });
        setFieldsLoaded(false);
        onChanged(); // the note exists now: refresh the list and the timeline
        loadFields(result.note_id);
      })
      .catch((failure: unknown) => setError(messageFor(failure, "Saving the note failed. Are all 3 services running?")))
      .finally(() => setSaving(false));
  }

  function handleFix() {
    if (saved === null) return;
    const id = saved.id;
    const fields: NoteFields = {
      body_part: bodyPart.trim() || null,
      severity: severity ? Number(severity) : null,
      note_date: noteDate || null,
    };
    setFixing(true);
    setError("");
    fixFields(id, fields)
      .then(() => {
        if (active.current !== id) return;
        setSaved(null); // the fields were locked while saving, so what was saved is what was shown
        setMessage("Fixes saved.");
        onChanged();
      })
      .catch((failure: unknown) => {
        if (active.current === id) setError(messageFor(failure, "Saving the fixes failed. Check the fields and try again."));
      })
      .finally(() => setFixing(false));
  }

  return (
    <section className="add-note">
      <h2>Add a note</h2>
      <p className="sub">The body part, severity and date are read for you, and you can fix them after saving.</p>
      <form onSubmit={handleSave}>
        <textarea
          id="new-note"
          aria-label="New note"
          rows={3}
          placeholder="e.g. Left knee sore after a 5k run, about 4/10."
          value={text}
          maxLength={20000}
          disabled={saving}
          onChange={(event) => setText(event.target.value)}
        />
        <button type="submit" disabled={saving || saved !== null || text.trim() === ""}>
          {saving ? "Saving… reading the fields" : "Save note"}
        </button>
        {saved !== null && <p className="saved-message">Confirm or fix the fields below before adding another note.</p>}
      </form>

      {error && <p className="error">{error}</p>}
      {message && <p className="saved-message">{message}</p>}

      {saved !== null && (
        <div className="confirm">
          <p>
            {saved.created ? "Saved." : "This note was already saved."}{" "}
            {fieldsLoaded && "Are these fields right? Fix any that are wrong; leave one empty if it isn't known."}
          </p>
          {fieldsError && <Failed message={fieldsError} onRetry={() => loadFields(saved.id)} />}
          {!fieldsLoaded && !fieldsError && <p className="loading">Loading the fields it read…</p>}
          {fieldsLoaded && (
            <fieldset className="confirm-fields" disabled={fixing}>
              <div className="filters">
                <label>
                  Body part
                  <input value={bodyPart} maxLength={100} onChange={(event) => setBodyPart(event.target.value)} />
                </label>
                <label>
                  Severity
                  <select value={severity} onChange={(event) => setSeverity(event.target.value)}>
                    <option value="">Unknown</option>
                    {Array.from({ length: 10 }, (_, i) => String(i + 1)).map((level) => (
                      <option key={level} value={level}>
                        {level}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Date
                  <input type="date" value={noteDate} onChange={(event) => setNoteDate(event.target.value)} />
                </label>
              </div>
            </fieldset>
          )}
          <div className="confirm-buttons">
            <button type="button" className="secondary" disabled={fixing} onClick={() => setSaved(null)}>
              {fieldsLoaded ? "Looks right" : "Skip"}
            </button>
            {fieldsLoaded && (
              <button type="button" disabled={fixing} onClick={handleFix}>
                {fixing ? "Saving…" : "Save fixes"}
              </button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

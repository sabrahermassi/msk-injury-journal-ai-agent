import { useState, type FormEvent } from "react";
import { saveNote } from "./api";
import { messageFor } from "../server-message";
import CheckFields from "./CheckFields";

// Project 4.1: type a new note and save it. The fields the model read are shown to confirm or fix,
// because a wrong field otherwise ends up silently in the filters, counts and timeline.
// `deleted`: a note deleted from the list below has no fields left to fix, so its form closes.
export default function AddNote({ deleted, onChanged }: { deleted: ReadonlySet<number>; onChanged: () => void }) {
  const [text, setText] = useState("");
  const [saving, setSaving] = useState(false); // the note is being saved: the box is locked
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [saves, setSaves] = useState(0); // goes up with each save: the same text can give the same note id again
  const [lastSaved, setSaved] = useState<{ id: number; created: boolean } | null>(null);
  const saved = lastSaved !== null && deleted.has(lastSaved.id) ? null : lastSaved;

  function handleSave(event: FormEvent) {
    event.preventDefault();
    if (saved !== null) return; // confirm or fix the last note first: its edits are never thrown away
    setSaving(true);
    setError("");
    setMessage("");
    saveNote(text)
      .then((result) => {
        setText(""); // the box was locked while saving, so this is exactly the text that was saved
        setSaves((n) => n + 1);
        setSaved({ id: result.note_id, created: result.created });
        onChanged(); // the note exists now: refresh the list and the timeline
      })
      .catch((failure: unknown) => setError(messageFor(failure, "Saving the note failed. Are all 3 services running?")))
      .finally(() => setSaving(false));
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
        <CheckFields
          key={saves}
          noteId={saved.id}
          created={saved.created}
          onSkip={() => setSaved(null)}
          onFixed={() => {
            setSaved(null);
            setMessage("Fixes saved.");
            onChanged();
          }}
        />
      )}
    </section>
  );
}

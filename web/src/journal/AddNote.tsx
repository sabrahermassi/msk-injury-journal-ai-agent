import { useState, type FormEvent } from "react";
import { fetchNote, type Note } from "../ask-notes/api";
import Fold from "../Fold";
import { saveNote } from "./api";
import { messageFor } from "../server-message";
import CheckFields from "./CheckFields";

// The note's fields, so its form opens filled in. After a second, or a failure, the form opens and loads them itself.
function fieldsOf(noteId: number): Promise<Note | undefined> {
  const late = new Promise<undefined>((resolve) => setTimeout(resolve, 1000));
  return Promise.race([fetchNote(noteId).catch(() => undefined), late]);
}

const NAMED_CHARS = 40; // enough of a note to tell which one it is
const shortened = (text: string) => (text.length > NAMED_CHARS ? `${text.slice(0, NAMED_CHARS).trimEnd()}…` : text);

// The fields the model read are shown to fix: a wrong one would end up silently in the filters, counts and timeline.
// `deleted`: a note deleted from the list below has no fields left to fix, so its form closes.
export default function AddNote({
  deleted,
  listEdit,
  onEdited,
  onChanged,
}: {
  deleted: ReadonlySet<number>;
  listEdit: { id: number } | null; // corrected in the list: a form still open here holds its old values
  onEdited: () => void;
  onChanged: () => void;
}) {
  const [text, setText] = useState("");
  const [saving, setSaving] = useState(false); // the note is being saved: the box is locked
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [lost, setLost] = useState<{ id: number; text: string; message: string } | null>(null); // failed after its form closed
  const [saves, setSaves] = useState(0); // goes up with each save: the same text can give the same note id again
  const [lastSaved, setSaved] = useState<{ id: number; created: boolean; text: string; fields?: Note } | null>(null);
  const saved = lastSaved !== null && deleted.has(lastSaved.id) ? null : lastSaved;
  const [seenEdit, setSeenEdit] = useState(listEdit);
  if (listEdit !== seenEdit) {
    setSeenEdit(listEdit);
    if (listEdit?.id === lastSaved?.id) setSaved(null);
  }

  function handleSave(event: FormEvent) {
    event.preventDefault();
    if (saved !== null) return; // confirm or fix the last note first: its edits are never thrown away
    setSaving(true);
    setError("");
    setMessage("");
    setLost(null);
    saveNote(text)
      .then(async (result) => {
        const fields = await fieldsOf(result.note_id);
        setText(""); // the box was locked while saving, so this is exactly the text that was saved
        setSaves((n) => n + 1);
        setSaved({ id: result.note_id, created: result.created, text, fields });
        onChanged(); // the note exists now: refresh the list and the timeline
      })
      .catch((failure: unknown) => setError(messageFor(failure, "Saving the note failed. Try again in a moment.")))
      .finally(() => setSaving(false));
  }

  return (
    <section className="add-note">
      <h2>Add a note</h2>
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
          {saving ? "Saving your note…" : "Save note"}
        </button>
      </form>

      {error && <p className="error">{error}</p>}
      <Fold open={message !== ""}>
        <p className="note-saved" role="status">
          {message}
        </p>
      </Fold>

      {lost && !deleted.has(lost.id) && (
        <p className="error" role="alert">
          Your changes to “{shortened(lost.text)}” were not saved. {lost.message}
        </p>
      )}

      <Fold open={saved !== null}>
        {saved !== null && (
          <>
            <p className="note-saved" role="status">
              {saved.created ? "✓ Note saved" : "✓ This note was already saved"}
            </p>
            {text.trim() !== "" && <p className="saved-message">Finish with the details below to save another note.</p>}
            <CheckFields
              key={saves}
              noteId={saved.id}
              initial={saved.fields}
              created={saved.created}
              onSkip={() => {
                setSaved(null);
                setMessage("✓ Note saved. You can find it under Latest entries.");
              }}
              onSaved={onEdited}
              onLost={(message) => setLost({ id: saved.id, text: saved.text, message })}
              onFixed={() => {
                setSaved(null);
                setMessage("✓ Note saved with your fixes. You can find it under Latest entries.");
                onChanged();
              }}
            />
          </>
        )}
      </Fold>
    </section>
  );
}

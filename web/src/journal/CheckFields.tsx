import { useEffect, useRef, useState } from "react";
import { fetchNote } from "../ask-notes/api";
import { messageFor } from "../server-message";
import { fixFields, type JournalNote } from "./api";
import Failed from "./Failed";
import PainSlider from "./PainSlider";

// Body part, pain level and date as the form holds them ("" = unknown).
const asShown = (note: Pick<JournalNote, "body_part" | "severity" | "note_date">): [string, string, string] => [
  note.body_part ?? "",
  note.severity === null ? "" : String(note.severity),
  note.note_date ?? "",
];

// The fields the model read from the note just saved, to confirm or fix. Each saved note gets its own form (a new `key`), so a
// late answer about a note that was skipped or deleted can't change the next one.
export default function CheckFields({
  noteId,
  initial,
  created,
  onSkip,
  onSaved,
  onFixed,
  onLost,
}: {
  noteId: number;
  initial?: Pick<JournalNote, "body_part" | "severity" | "note_date">; // already at hand: the form opens filled in
  created?: boolean; // left out: an older note is being edited, not a new one checked
  onSkip: () => void;
  onSaved: () => void; // the note changed, even if this form has closed meanwhile
  onFixed: () => void;
  onLost: (message: string) => void; // the save failed after this form had closed
}) {
  const [fixing, setFixing] = useState(false); // the fixes are being saved: the fields are locked
  const [error, setError] = useState("");
  // The fields load after the save: a failed load must not look like a failed save.
  const [start] = useState(() => (initial ? asShown(initial) : null));
  const [fieldsLoaded, setFieldsLoaded] = useState(start !== null);
  const [fieldsError, setFieldsError] = useState("");
  const [attempt, setAttempt] = useState(0); // "Try again" adds one
  // The fields as the form shows them (strings: "" = unknown).
  const [bodyPart, setBodyPart] = useState(start?.[0] ?? "");
  const [severity, setSeverity] = useState(start?.[1] ?? "");
  const [noteDate, setNoteDate] = useState(start?.[2] ?? "");
  const [loaded, setLoaded] = useState(start ? JSON.stringify(start) : ""); // the fields as read, to tell whether one was changed
  const shown = useRef(false); // false once this form is gone
  const form = useRef<HTMLDivElement>(null);

  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
    };
  }, []);

  // Read even when the fields are at hand: the list they came from may not have the last save yet.
  useEffect(() => {
    let current = true;
    fetchNote(noteId)
      .then((note) => {
        if (!current) return;
        const fields = asShown(note);
        const was = start ?? ["", "", ""];
        setBodyPart((now) => (now === was[0] ? fields[0] : now)); // what was typed meanwhile stays
        setSeverity((now) => (now === was[1] ? fields[1] : now));
        setNoteDate((now) => (now === was[2] ? fields[2] : now));
        setLoaded(JSON.stringify(fields));
        setFieldsLoaded(true);
      })
      .catch((failure: unknown) => {
        // with fields already shown, Save reads them again and says if that fails
        if (current && !start) setFieldsError(`The note is saved, but its details couldn't be loaded. ${messageFor(failure, "")}`.trim());
      });
    return () => {
      current = false;
    };
  }, [noteId, attempt, start]);

  const changed = fieldsLoaded && JSON.stringify([bodyPart, severity, noteDate]) !== loaded;

  // A closing form is still on screen for its slide, but nobody reads it any more.
  const open = () => shown.current && !form.current?.closest("[inert]");

  function handleFix() {
    const [partWas, severityWas, dateWas] = JSON.parse(loaded) as string[];
    setFixing(true);
    setError("");
    // All three fields are replaced, so an untouched one is read again: it may have been corrected on another page meanwhile.
    fetchNote(noteId)
      .then((now) =>
        fixFields(noteId, {
          body_part: bodyPart === partWas ? now.body_part : bodyPart.trim() || null,
          severity: severity === severityWas ? now.severity : severity ? Number(severity) : null,
          note_date: noteDate === dateWas ? now.note_date : noteDate || null,
        }),
      )
      .then(() => {
        onSaved();
        if (open()) onFixed();
      })
      .catch((failure: unknown) => {
        const message = messageFor(failure, "Saving the fixes failed. Check the details and try again.");
        if (open()) setError(message);
        else onLost(message);
      })
      .finally(() => setFixing(false));
  }

  return (
    <div className="confirm" ref={form}>
      <p>
        {created !== undefined && `${created ? "Saved." : "This note was already saved."} ${fieldsLoaded ? "Are these details right? " : ""}`}
        {fieldsLoaded && "Fix any that are wrong; leave one empty if it isn't known."}
      </p>
      {fieldsError && (
        <Failed
          message={fieldsError}
          onRetry={() => {
            setFieldsError("");
            setAttempt((n) => n + 1);
          }}
        />
      )}
      {!fieldsLoaded && !fieldsError && <p className="loading">Loading the details…</p>}
      {fieldsLoaded && (
        <fieldset className="confirm-fields" disabled={fixing}>
          <div className="filters">
            <label className="filter">
              Body part
              <input value={bodyPart} maxLength={100} onChange={(event) => setBodyPart(event.target.value)} />
            </label>
            <label className="filter">
              Date
              <input type="date" value={noteDate} onChange={(event) => setNoteDate(event.target.value)} />
            </label>
            <PainSlider
              label="Pain"
              name="Pain level"
              value={Number(severity || 0)}
              words={severity ? `${severity} out of 10` : "Not known"}
              onChange={(level) => setSeverity(level ? String(level) : "")}
            />
          </div>
        </fieldset>
      )}
      {error && <p className="error">{error}</p>}
      <div className="confirm-buttons">
        {fieldsLoaded && (
          <button type="button" className={changed ? undefined : "secondary"} disabled={fixing || !changed} onClick={handleFix}>
            {fixing ? "Saving…" : "Save fixes"}
          </button>
        )}
        <button type="button" className={changed || created === undefined ? "secondary" : undefined} disabled={fixing} onClick={onSkip}>
          {created === undefined ? "Cancel" : fieldsLoaded ? "Looks right" : "Skip"}
        </button>
      </div>
    </div>
  );
}

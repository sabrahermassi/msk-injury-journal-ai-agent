import { callApi } from "./call-api";
import { useEffect, useRef, useState, type ReactNode } from "react";
import Fold from "./Fold";
import { failure, messageFor } from "./server-message";

type What = "PDF" | "note" | "fact";

async function deleteAt(url: string): Promise<void> {
  const response = await callApi(url, { method: "DELETE" });
  // 404: already gone, for example when the answer to the first try was lost.
  if (!response.ok && response.status !== 404) throw await failure(response, "Deleting failed");
}

// The second click, to confirm. `onBusy` tells the row that a delete is on its way.
export function DeleteQuestion({
  url,
  what,
  onDeleted,
  onCancel,
  onBusy,
}: {
  url: string;
  what: What;
  onDeleted: () => void;
  onCancel: () => void;
  onBusy: (busy: boolean) => void;
}) {
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState("");
  const cancel = useRef<HTMLButtonElement>(null);

  // Without this, a keyboard user has to look for the question; after a failed delete it is asked again.
  useEffect(() => {
    if (!deleting) cancel.current?.focus({ preventScroll: true }); // Fold scrolls to it, softly, once it is open
  }, [deleting]);

  function busy(now: boolean) {
    setDeleting(now);
    onBusy(now);
  }

  function handleDelete() {
    busy(true);
    setError("");
    deleteAt(url)
      .then(onDeleted)
      .catch((problem: unknown) => {
        setError(messageFor(problem, `Deleting this ${what} failed. Try again.`));
        busy(false);
      });
  }

  return (
    <div className="delete-confirm" role="group" aria-label={`Delete this ${what}?`}>
      <p>Delete this {what}? You can't undo this.</p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="delete-buttons">
        {/* detail > 1: the second half of a double click on the first Delete button must not confirm. */}
        <button type="button" className="secondary danger" disabled={deleting} onClick={(event) => event.detail <= 1 && handleDelete()}>
          {deleting ? "Deleting…" : "Yes, delete"}
        </button>
        <button ref={cancel} type="button" className="secondary" disabled={deleting} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

// Delete a saved PDF or fact for good. The button stays where it is and the question opens in the place the caller gives it,
// like a note's (NoteList).
export default function DeleteButton({
  url,
  what,
  onDeleted,
  children,
}: {
  url: string;
  what: Exclude<What, "note">;
  onDeleted: () => void;
  children: (button: ReactNode, question: ReactNode) => ReactNode;
}) {
  const [asking, setAsking] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const open = useRef<HTMLButtonElement>(null);

  return children(
    <button
      ref={open}
      type="button"
      className="secondary"
      disabled={deleting}
      aria-label={`Delete this ${what}`}
      aria-expanded={asking}
      onClick={() => setAsking(true)}
    >
      Delete
    </button>,
    <Fold open={asking} reveal>
      <DeleteQuestion
        url={url}
        what={what}
        onDeleted={onDeleted}
        onBusy={setDeleting}
        onCancel={() => {
          setAsking(false);
          open.current?.focus();
        }}
      />
    </Fold>,
  );
}

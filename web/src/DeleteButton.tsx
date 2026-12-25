import { callApi } from "./call-api";
import { useEffect, useRef, useState } from "react";
import { failure, messageFor } from "./server-message";

async function deleteAt(url: string): Promise<void> {
  const response = await callApi(url, { method: "DELETE" });
  // 404: already gone, for example when the answer to the first try was lost.
  if (!response.ok && response.status !== 404) throw await failure(response, "Deleting failed");
}

// Delete one saved thing for good. The second click, to confirm, is on the page itself.
export default function DeleteButton({ url, what, onDeleted }: { url: string; what: "PDF" | "note" | "fact"; onDeleted: () => void }) {
  const [step, setStep] = useState<"idle" | "asking" | "deleting">("idle");
  const [error, setError] = useState("");
  const cancel = useRef<HTMLButtonElement>(null);
  const open = useRef<HTMLButtonElement>(null);
  const closed = useRef(false); // Cancel was pressed: the focus goes back to the Delete button

  // The button that had the focus is replaced: without this, a keyboard user is sent back to the top of the page.
  useEffect(() => {
    if (step === "asking") cancel.current?.focus();
    if (step === "idle" && closed.current) open.current?.focus();
  }, [step]);

  function handleDelete() {
    setStep("deleting");
    setError("");
    deleteAt(url)
      .then(onDeleted)
      .catch((problem: unknown) => {
        setError(messageFor(problem, `Deleting this ${what} failed. Try again.`));
        setStep("asking");
      });
  }

  if (step === "idle") {
    return (
      <button ref={open} type="button" className="secondary" aria-label={`Delete this ${what}`} onClick={() => setStep("asking")}>
        Delete
      </button>
    );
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
        <button type="button" className="secondary danger" disabled={step === "deleting"} onClick={(event) => event.detail <= 1 && handleDelete()}>
          {step === "deleting" ? "Deleting…" : "Yes, delete"}
        </button>
        <button
          ref={cancel}
          type="button"
          className="secondary"
          disabled={step === "deleting"}
          onClick={() => {
            closed.current = true;
            setError("");
            setStep("idle");
          }}
        >
          Cancel
        </button>
      </div>
    </div>
  );
}

import { useEffect, useState } from "react";
import DeleteButton from "../DeleteButton";
import Failed from "../journal/Failed";
import { messageFor } from "../server-message";
import { fetchFacts, type Fact } from "./api";

// What the agent remembers across chats, folded at the bottom of the Ask page. It loads when the page is shown, so it opens
// filled in, and again when it is opened or `version` goes up (a fact was saved).
export default function Facts({ visible, version }: { visible: boolean; version: number }) {
  const [open, setOpen] = useState(false);
  const [facts, setFacts] = useState<Fact[] | null>(null);
  const [deleted, setDeleted] = useState<ReadonlySet<number>>(new Set()); // ids: a list asked for before a delete still holds one
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0); // "Try again" adds one: the list loads again

  useEffect(() => {
    if (!visible) return;
    let current = true; // false once a newer request started: a late, older answer is ignored
    fetchFacts()
      .then((found) => {
        if (!current) return;
        setFacts(found);
        setError("");
      })
      .catch((failure: unknown) => {
        if (current) setError(messageFor(failure, "Could not load what the agent remembers. Try again in a moment."));
      });
    return () => {
      current = false;
    };
  }, [visible, open, version, attempt]);

  const shown = facts && facts.filter((fact) => !deleted.has(fact.id));

  return (
    <details className="facts" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>What the agent remembers</summary>
      {error && (
        <Failed
          message={error}
          onRetry={() => {
            setError("");
            setAttempt((n) => n + 1);
          }}
        />
      )}
      {shown === null && !error && <p className="loading">Loading…</p>}
      {shown !== null && shown.length === 0 && (
        <p className="empty">Nothing yet. To add a fact, write "Remember that ..." in the box above, for example "Remember that I'm left-handed."</p>
      )}
      {shown !== null && shown.length > 0 && (
        <ul>
          {shown.map((fact) => (
            <li key={fact.id}>
              <DeleteButton url={`/api/facts/${fact.id}`} what="fact" onDeleted={() => setDeleted((all) => new Set(all).add(fact.id))}>
                {(remove, question) => (
                  <>
                    <span className="fact-text">{fact.text}</span>
                    {remove}
                    {question}
                  </>
                )}
              </DeleteButton>
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

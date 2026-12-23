import { useEffect, useState } from "react";
import DeleteButton from "../DeleteButton";
import Failed from "../journal/Failed";
import { messageFor } from "../server-message";
import { fetchFacts, type Fact } from "./api";

// What the agent remembers across chats, folded at the bottom of the Ask page. It loads each time it is opened, and again when
// `version` goes up: a fact was saved while it was open.
export default function Facts({ version }: { version: number }) {
  const [open, setOpen] = useState(false);
  const [facts, setFacts] = useState<Fact[] | null>(null);
  const [deleted, setDeleted] = useState<ReadonlySet<number>>(new Set()); // ids: a list asked for before a delete still holds one
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0); // "Try again" adds one: the list loads again

  useEffect(() => {
    if (!open) return;
    let current = true; // false once a newer request started: a late, older answer is ignored
    fetchFacts()
      .then((found) => {
        if (!current) return;
        setFacts(found);
        setError("");
      })
      .catch((failure: unknown) => {
        if (current) setError(messageFor(failure, "Could not load what the agent remembers. Are all 3 services running?"));
      });
    return () => {
      current = false;
    };
  }, [open, version, attempt]);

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
              <span className="fact-text">{fact.text}</span>
              <DeleteButton
                url={`/api/facts/${fact.id}`}
                what="fact"
                onDeleted={() => setDeleted((all) => new Set(all).add(fact.id))}
              />
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

import { useEffect, useState } from "react";
import { messageFor } from "../server-message";
import { fetchNotes, type JournalNote } from "./api";

// The newest notes, for Your progress, New entry and Search. A new `version` loads them again.
export function useLatestNotes(version = 0) {
  const [notes, setNotes] = useState<JournalNote[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true; // false once a newer request started: a late, older answer is ignored
    fetchNotes("", {})
      .then((found) => {
        if (!current) return;
        setNotes(found);
        setError("");
      })
      .catch((failure: unknown) => {
        if (current) setError(messageFor(failure, "Could not load your latest notes. Are all 3 services running?"));
      });
    return () => {
      current = false;
    };
  }, [version, attempt]);

  function reload() {
    setAttempt((n) => n + 1);
  }

  function retry() {
    setError("");
    reload();
  }

  return { notes, error, attempt, reload, retry };
}

import { useEffect, useState } from "react";
import { messageFor } from "../server-message";
import { fetchSummary, type InjurySummary } from "./api";

// The counts for the right column, from the doctor summary (saved fields only, no model).
// `version` changes when the page is shown or a note changes: the counts reload (0 = not shown yet, nothing loads).
export function useRecord(version: number) {
  const [injuries, setInjuries] = useState<InjurySummary[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (version === 0) return;
    let current = true; // false once a newer request started: a late, older answer is ignored
    fetchSummary("", "")
      .then((found) => {
        if (!current) return;
        setInjuries(found);
        setError("");
      })
      .catch((failure: unknown) => {
        if (current) setError(messageFor(failure, "Could not count your records. Are all 3 services running?"));
      });
    return () => {
      current = false;
    };
  }, [version, attempt]);

  function retry() {
    setError("");
    setAttempt((n) => n + 1);
  }

  return { injuries, error, retry };
}

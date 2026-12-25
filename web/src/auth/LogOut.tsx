import { useState } from "react";
import { messageFor } from "../server-message";
import { logOut } from "./api";

export default function LogOut({ email, onDone }: { email: string | null; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function leave() {
    setBusy(true);
    setError(null);
    try {
      await logOut();
      onDone();
    } catch (problem) {
      setError(messageFor(problem, "You are still logged in. Try again."));
      setBusy(false);
    }
  }

  return (
    <>
      <div className="who">
        <span title={email ?? undefined}>{email}</span>
        <button type="button" className="secondary" disabled={busy} onClick={leave}>Log out</button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
    </>
  );
}

import { useState } from "react";
import { messageFor } from "../server-message";
import { deleteAccount, Refused } from "./api";
import "./DeletePage.css";

export default function DeletePage({ onDeleted, onCancel }: { onDeleted: () => void; onCancel: () => void }) {
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await deleteAccount(password);
      onDeleted();
    } catch (problem) {
      setError(problem instanceof Refused ? problem.message : messageFor(problem, "Your account was not deleted. Try again."));
      setBusy(false);
    }
  }

  return (
    <main className="card delete-account">
      <h1>Delete my account</h1>
      <p>This deletes everything you saved, and it cannot be undone:</p>
      <ul>
        <li>your account, notes and PDFs</li>
        <li>what the agent remembers about you, and your chats</li>
        <li>the records of your questions</li>
      </ul>
      <p className="backups">Backups are kept 30 days. If backups stop working, the last good one is kept until a newer one exists.</p>
      <form onSubmit={submit}>
        <label>
          Your password
          <input type="password" autoComplete="current-password" required value={password} onChange={(event) => setPassword(event.target.value)} />
        </label>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="actions">
          <button type="submit" className="final" disabled={busy}>{busy ? "Deleting…" : "Delete everything"}</button>
          <button type="button" className="secondary" disabled={busy} onClick={onCancel}>Cancel</button>
        </div>
      </form>
    </main>
  );
}

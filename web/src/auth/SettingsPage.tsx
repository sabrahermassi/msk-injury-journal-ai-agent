import { useState } from "react";
import { messageFor } from "../server-message";
import { logOut, logOutAll, Refused } from "./api";
import "./SettingsPage.css";

export default function SettingsPage({ email, onLogOut, onDelete }: { email: string | null; onLogOut: () => void; onDelete: () => void }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<{ everywhere: boolean; message: string } | null>(null);

  async function leave(everywhere: boolean) {
    setBusy(true);
    setFailed(null);
    try {
      await (everywhere ? logOutAll() : logOut());
      onLogOut();
    } catch (problem) {
      // Only a refusal is certain. With no answer, or a server error, you may have been logged out before it failed.
      const unsure = "Logging out could not be confirmed, so you may still be logged in.";
      const fallback =
        problem instanceof Refused
          ? "You are still logged in. Try again."
          : problem instanceof TypeError
            ? "The connection was lost, so you may still be logged in. Try again."
            : `${unsure} Try again.`;
      // The server's own message says what is wrong, not whether you were logged out.
      const server = messageFor(problem, "");
      setFailed({ everywhere, message: server ? `${unsure} ${server}` : fallback });
      setBusy(false);
    }
  }

  const error = (everywhere: boolean) =>
    failed?.everywhere === everywhere && <p className="error" role="alert">{failed.message}</p>;

  return (
    <main>
      <header className="page-head">
        <h1>Settings</h1>
        <p>Manage your account.</p>
      </header>
      <div className="settings">
        <section className="card">
          <div>
            <h2>Your account</h2>
            <p>{email}</p>
          </div>
          <button type="button" className="secondary" disabled={busy} onClick={() => leave(false)}>Log out</button>
          {error(false)}
        </section>
        <section className="card">
          <div>
            <h2>All devices</h2>
            <p>Log out on every phone and computer, including this one.</p>
          </div>
          <button type="button" className="secondary" disabled={busy} onClick={() => leave(true)}>Log out everywhere</button>
          {error(true)}
        </section>
        <section className="card">
          <div>
            <h2>Delete my account</h2>
            <p>Delete everything you saved. You are asked for your password first.</p>
          </div>
          <button type="button" className="secondary danger" disabled={busy} onClick={onDelete}>Delete my account</button>
        </section>
      </div>
    </main>
  );
}

import { useId, useState } from "react";
import sprig from "../art/sprig.png";
import Brand from "../Brand";
import Icon from "../Icon";
import { messageFor } from "../server-message";
import { acceptInvite, logIn, Refused, resetPassword } from "./api";
import "./AccountPage.css";

const MIN_PASSWORD = 12; // Python checks it too, and has the last word

// The code of an invite or a reset link is after the #, which browsers never send. Read when it is used: another link of the
// same kind, opened in the same tab, changes it without loading the page again.
const linkCode = () => window.location.hash.slice(1);

// What the app does, beside the form on a wide screen.
const POINTS = [
  { head: "Write a note or add a PDF", text: "Pain and what helped, or a medical report.",
    icon: <><path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" /></> },
  { head: "Ask, and see the source", text: "Every answer points to your own note or PDF.",
    icon: <><circle cx="11" cy="11" r="7" /><path d="m20 20-4-4" /></> },
  { head: "You stay in charge", text: "Nothing is saved or changed without your yes.",
    icon: <><path d="m9 11 3 3 8-8" /><path d="M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h9" /></> },
];

export function AccountCard({ title, intro, children }: { title: string; intro?: string; children: React.ReactNode }) {
  return (
    <div className="account">
      <aside>
        <img src={sprig} alt="" />
        <div>
          <Brand />
          <p className="headline">Your injuries, remembered.</p>
          <p className="warm">Small notes today make the next visit easier.</p>
          <ul>
            {POINTS.map(({ head, text, icon }) => (
              <li key={head}>
                <span className="dot" aria-hidden="true"><Icon>{icon}</Icon></span>
                <span><strong>{head}</strong><span>{text}</span></span>
              </li>
            ))}
          </ul>
        </div>
      </aside>
      <div className="account-form">
        <Brand />
        <main className="card">
          <h1>{title}</h1>
          {intro && <p className="intro">{intro}</p>}
          {children}
        </main>
      </div>
    </div>
  );
}

export function LogInPage({ notice, onDone }: { notice: string | null; onDone: (email: string) => void }) {
  return (
    <AccountCard title="Log in" intro="Your notes are shown only to you.">
      {notice && <p className="notice" role="status">{notice}</p>}
      <AccountForm withEmail passwordLabel="Password" button="Log in" onDone={onDone} send={logIn} />
      <p className="foot">New accounts are by invite only. Forgot your password? Ask the person who invited you for a reset link.</p>
    </AccountCard>
  );
}

export function InvitePage({ onDone }: { onDone: (email: string) => void }) {
  return (
    <AccountCard title="Create your account" intro="You were invited. This link works once.">
      <AccountForm withEmail newPassword passwordLabel="Choose a password" button="Create account" onDone={onDone}
        send={(email, password) => acceptInvite(linkCode(), email, password)} />
      <p className="foot">Already have an account? <a href="/">Log in</a></p>
    </AccountCard>
  );
}

export function ResetPage({ onDone }: { onDone: () => void }) {
  return (
    <AccountCard title="Choose a new password" intro="You will be logged out on every device. Then log in with the new password.">
      <AccountForm newPassword passwordLabel="New password" button="Save new password" onDone={onDone}
        send={(_email, password) => resetPassword(linkCode(), password)} />
    </AccountCard>
  );
}

function AccountForm({ withEmail = false, newPassword = false, passwordLabel, button, send, onDone }: {
  withEmail?: boolean;
  newPassword?: boolean;
  passwordLabel: string;
  button: string;
  send: (email: string, password: string) => Promise<void>;
  onDone: (email: string) => void;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [shown, setShown] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hint = useId();

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await send(email, password);
      onDone(email.trim().toLowerCase()); // as the server stores it
    } catch (problem) {
      setError(problem instanceof Refused ? problem.message : messageFor(problem, "Something went wrong. Try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit}>
      {withEmail && (
        <label>
          Email
          <input type="email" autoComplete="username" required autoFocus value={email} onChange={(event) => setEmail(event.target.value)} />
        </label>
      )}
      <label>
        {passwordLabel}
        <input type={shown ? "text" : "password"} autoComplete={newPassword ? "new-password" : "current-password"} required
          autoFocus={!withEmail} minLength={newPassword ? MIN_PASSWORD : undefined} aria-describedby={newPassword ? hint : undefined}
          value={password} onChange={(event) => setPassword(event.target.value)} />
      </label>
      {newPassword && <p className="hint" id={hint}>At least {MIN_PASSWORD} characters.</p>}
      <label className="show">
        <input type="checkbox" checked={shown} onChange={(event) => setShown(event.target.checked)} />
        Show password
      </label>
      {error && <p className="error" role="alert">{error}</p>}
      <button type="submit" disabled={busy}>{button}</button>
    </form>
  );
}

import { useEffect, useState } from "react";
import App from "../App";
import { onLoggedOut } from "../call-api";
import Failed from "../journal/Failed";
import { messageFor } from "../server-message";
import { AccountCard, InvitePage, LogInPage, ResetPage } from "./AccountPage";
import { fetchMe, type Me } from "./api";

type State =
  | { at: "checking" }
  | { at: "app"; me: Me }
  | { at: "login"; notice: string | null }
  | { at: "failed"; message: string }
  | { at: "invite" | "reset" };

function firstState(): State {
  if (window.location.pathname === "/invite") return { at: "invite" };
  if (window.location.pathname === "/reset") return { at: "reset" };
  return { at: "checking" };
}

// Shows the app only to someone who is logged in. Leaving the app removes it with everything it loaded,
// so the next person to log in on this browser never sees it.
export default function Gate() {
  const [state, setState] = useState<State>(firstState);

  useEffect(() => {
    onLoggedOut(() => setState((now) => (now.at === "app" ? { at: "login", notice: "You were logged out. Log in again." } : now)));
  }, []);

  const checking = state.at === "checking";
  useEffect(() => {
    if (!checking) return;
    let current = true;
    const show = (next: State) => current && setState(next);
    fetchMe().then(
      (me) => show(me ? { at: "app", me } : { at: "login", notice: null }),
      (error: unknown) => show({ at: "failed", message: messageFor(error, "The app could not be reached. Are all 3 services running?") }),
    );
    return () => {
      current = false;
    };
  }, [checking]);

  // The used code leaves the address bar.
  function leaveLink(next: State) {
    window.history.replaceState(null, "", "/");
    setState(next);
  }

  switch (state.at) {
    case "checking":
      return null;
    case "app":
      return <App email={state.me.email} onLogOut={() => setState({ at: "login", notice: null })} />;
    case "login":
      return <LogInPage notice={state.notice} onDone={() => setState({ at: "checking" })} />;
    case "invite":
      return <InvitePage onDone={() => leaveLink({ at: "checking" })} />;
    case "reset":
      return <ResetPage onDone={() => leaveLink({ at: "login", notice: "Your password is changed. Log in with the new one." })} />;
    case "failed":
      return (
        <AccountCard title="The app is not available">
          <Failed message={state.message} onRetry={() => setState({ at: "checking" })} />
        </AccountCard>
      );
  }
}

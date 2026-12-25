import { useEffect, useState } from "react";
import App from "../App";
import { newLogin, onLoggedOut } from "../call-api";
import Failed from "../journal/Failed";
import { messageFor } from "../server-message";
import { AccountCard, InvitePage, LogInPage, ResetPage } from "./AccountPage";
import { fetchMe, type Me } from "./api";
import { onOtherTab, tellTabs } from "./tabs";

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

  useEffect(
    () =>
      onOtherTab((account) =>
        setState((now) => {
          if (now.at === "checking") return { at: "checking" }; // the answer on its way may be older than this news: ask again
          if (now.at !== "app") return now;
          if (account === null) return { at: "login", notice: "You were logged out. Log in again." };
          return account.email === now.me.email ? now : { at: "checking" };
        }),
      ),
    [],
  );

  useEffect(() => {
    if (state.at !== "checking") return;
    let current = true;
    const show = (next: State) => current && setState(next);
    fetchMe().then(
      (me) => {
        if (!me) return show({ at: "login", notice: null });
        if (!current) return;
        newLogin();
        show({ at: "app", me });
      },
      (error: unknown) => show({ at: "failed", message: messageFor(error, "The app could not be reached. Are all 3 services running?") }),
    );
    return () => {
      current = false;
    };
  }, [state]);

  // The used code leaves the address bar.
  function leaveLink(next: State) {
    window.history.replaceState(null, "", "/");
    setState(next);
  }

  // The cookie changed with this answer: the other tabs hear it now, not after a later request that can fail.
  function loggedIn(email: string) {
    tellTabs({ email });
    leaveLink({ at: "checking" });
  }

  function leaveApp(notice: string | null) {
    tellTabs(null);
    setState({ at: "login", notice });
  }

  switch (state.at) {
    case "checking":
      return null;
    case "app":
      return <App email={state.me.email} onLogOut={() => leaveApp(null)} onDeleted={() => leaveApp("Your account is deleted.")} />;
    case "login":
      return <LogInPage notice={state.notice} onDone={loggedIn} />;
    case "invite":
      return <InvitePage onDone={loggedIn} />;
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

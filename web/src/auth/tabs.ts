// All tabs of a browser share one session cookie. A tab says who is logged in now, so no other tab goes on showing
// one person while it saves as another. null: logged out.

type Account = { email: string | null } | null;

const channel = new BroadcastChannel("account");

export const tellTabs = (account: Account) => channel.postMessage(account);

export function onOtherTab(listener: (account: Account) => void): () => void {
  const hear = (event: MessageEvent<Account>) => listener(event.data);
  channel.addEventListener("message", hear);
  return () => channel.removeEventListener("message", hear);
}

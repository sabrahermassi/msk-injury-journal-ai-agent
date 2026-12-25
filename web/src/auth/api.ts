// Project 4.2: the account calls. The session is in a cookie the page can't read, so none of these returns it.

import { callApi } from "../call-api";
import { failure } from "../server-message";

const FAILED = "Something went wrong. Try again.";

// The API refused and says why: the text is for the user.
export class Refused extends Error {}

async function send(path: string, body?: object): Promise<void> {
  const response = await callApi(path, {
    method: "POST",
    ...(body && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  if (response.ok) return;
  if (response.status >= 500) throw await failure(response, FAILED);
  const answer: { error?: unknown } | null = await response.json().catch(() => null);
  throw typeof answer?.error === "string" ? new Refused(answer.error) : new Error(FAILED);
}

export const logIn = (email: string, password: string) => send("/api/auth/login", { email, password });
export const acceptInvite = (code: string, email: string, password: string) => send("/api/auth/invite", { code, email, password });
export const resetPassword = (code: string, password: string) => send("/api/auth/reset", { code, password });
export const deleteAccount = (password: string) => send("/api/account/delete", { password });
export const logOut = () => send("/api/auth/logout");
export const logOutAll = () => send("/api/auth/logout-all");

export type Me = { email: string | null };

// null: not logged in.
export async function fetchMe(): Promise<Me | null> {
  const response = await callApi("/api/auth/me");
  if (response.status === 401) return null;
  if (!response.ok) throw await failure(response, "The app could not be reached. Try again in a moment.");
  return response.json();
}

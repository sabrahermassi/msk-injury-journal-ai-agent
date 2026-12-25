import { READ_TIMEOUT_MS } from "../config.js";
import { callPython } from "../python.js";
import { errorBody, failed } from "../python-errors.js";
import {
  Me,
  PythonRefusal,
  SessionStarted,
  type InviteRequest,
  type LogInRequest,
  type RefusalCode,
  type ResetRequest,
} from "./schemas.js";

// Python refused with one of the known codes. `refusal` is its text for the user.
export class AccountRefused extends Error {
  constructor(
    readonly code: RefusalCode,
    readonly refusal: string,
  ) {
    super(`Python refused: ${code}`);
  }
}

// Python's own check of the email failed. Everything else in the body passed Zod first.
export class BadEmail extends Error {}

// Project 4.2: the calls to the Python service for accounts. An interface, so tests can pass a fake.
export interface AuthClient {
  logIn(request: LogInRequest): Promise<string>; // the new session id
  acceptInvite(request: InviteRequest): Promise<string>; // the same, for the new account
  resetPassword(request: ResetRequest): Promise<void>;
  logOut(everywhere: boolean): Promise<void>;
  me(): Promise<Me>;
  deleteAccount(password: string): Promise<void>;
}

async function call(path: string, method: "GET" | "POST", body?: unknown): Promise<Response> {
  const response = await callPython(path, {
    method,
    ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    signal: AbortSignal.timeout(READ_TIMEOUT_MS),
  });
  if (response.ok) return response;
  const refusal = PythonRefusal.safeParse(await errorBody(response.clone()));
  if (refusal.success) throw new AccountRefused(refusal.data.detail.code, refusal.data.detail.message);
  if (path === "/auth/invite" && response.status === 422) throw new BadEmail();
  return failed(response, path);
}

// errorBody, because the error of a plain .json() quotes the text it could not read, and the route logs it.
const newSession = async (response: Response) => SessionStarted.parse(await errorBody(response)).session_id;

export const authClient: AuthClient = {
  logIn: async (request) => newSession(await call("/auth/login", "POST", request)),
  acceptInvite: async (request) => newSession(await call("/auth/invite", "POST", request)),
  async resetPassword(request) {
    await call("/auth/reset", "POST", request);
  },
  async logOut(everywhere) {
    await call(everywhere ? "/auth/logout-all" : "/auth/logout", "POST");
  },
  async deleteAccount(password) {
    await call("/account/delete", "POST", { password });
  },
  me: async () => Me.parse(await (await call("/auth/me", "GET")).json()),
};

import { AsyncLocalStorage } from "node:async_hooks";
import type { RequestHandler, Response as ExpressResponse } from "express";
import { z } from "zod";

// Every call to the Python service goes through callPython, which adds the session of the browser that asked.
// Python decides whether the session is good and whose it is: this API never names a user.

const PYTHON_URL = process.env.PYTHON_URL ?? "http://localhost:8000";
export const SESSION_COOKIE = "session";
const SESSION_ID = /^[\w-]{1,200}$/;

const NoSessionBody = z.object({ detail: z.object({ code: z.literal("no_session"), message: z.string() }) });

// Python answered 401 no_session: this browser is not logged in. `message` is Python's text for the user.
class NoSession extends Error {}

const session = new AsyncLocalStorage<string | undefined>();

function sessionIn(cookies: string | undefined): string | undefined {
  for (const pair of (cookies ?? "").split(";")) {
    const [name, value] = pair.trim().split("=", 2);
    if (name === SESSION_COOKIE && value !== undefined && SESSION_ID.test(value)) return value;
  }
  return undefined;
}

// Keeps the cookie's session id for the calls this request makes. An X-Session-Id header from the browser is never read.
export const withSession: RequestHandler = (req, _res, next) => session.run(sessionIn(req.headers.cookie), next);

export async function callPython(path: string, init: RequestInit): Promise<Response> {
  const headers = new Headers(init.headers);
  const id = session.getStore();
  if (id !== undefined) headers.set("X-Session-Id", id);
  const response = await fetch(`${PYTHON_URL}${path}`, { ...init, headers });
  if (response.status === 401) {
    const body = NoSessionBody.safeParse(await response.clone().json().catch(() => null));
    if (body.success) throw new NoSession(body.data.detail.message);
  }
  return response;
}

// For a route's catch: answers 401 when the browser is not logged in, and says whether it did. Only this code means "log in".
export function refusedNoSession(res: ExpressResponse, error: unknown): boolean {
  if (!(error instanceof NoSession)) return false;
  res.status(401).json({ error: error.message, code: "no_session" });
  return true;
}

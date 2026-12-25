import type { Response as ExpressResponse } from "express";
import { z } from "zod";
import { refusedNoSession } from "./python.js";

// How a failed call to Python reaches the page, for every project's client and routes.

// Python's error body, like {"detail": "This card has expired or was already handled. Ask again."}
export const PythonError = z.object({ detail: z.string() });

// Python answered 503: the database or a model is down. `message` is Python's text for the user, and it is safe to show.
class PythonUnavailable extends Error {}

// For a client: the JSON of a failed answer, or null when it isn't JSON. Running out of time while reading it is still a 504.
export async function errorBody(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch (error) {
    if (ranOutOfTime(error)) throw error;
    return null;
  }
}

// For a client: turn a failed answer into an error. Only a 503 keeps its message.
export async function failed(response: Response, path: string): Promise<never> {
  if (response.status === 503) {
    const body = PythonError.safeParse(await errorBody(response));
    if (body.success) throw new PythonUnavailable(body.data.detail);
  }
  throw new Error(`Python service answered ${response.status} on ${path}`);
}

// The call ran out of time: AbortSignal.timeout gives this error, while waiting for the answer or while reading it.
export function ranOutOfTime(error: unknown): boolean {
  return error instanceof Error && error.name === "TimeoutError";
}

export const TOO_SLOW = "The AI service took too long to answer. Try again. If it happens again, restart the AI service.";

// For a route: 401 when not logged in, 503 with Python's message, 504 on a time-out,
// or 502 with the route's own text for any other failure.
export function sendFailure(res: ExpressResponse, error: unknown, fallback: string, tooSlow = TOO_SLOW): void {
  if (refusedNoSession(res, error)) return;
  console.error(error);
  if (error instanceof PythonUnavailable) res.status(503).json({ error: error.message });
  else if (ranOutOfTime(error)) res.status(504).json({ error: tooSlow });
  else res.status(502).json({ error: fallback });
}

// For the answer stream, which sends its failures as events: Python's message for a 503, or the route's own text.
export function streamFailure(error: unknown, fallback: string): string {
  return error instanceof PythonUnavailable ? error.message : fallback;
}

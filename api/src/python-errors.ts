import type { Response as ExpressResponse } from "express";
import { z } from "zod";

// How a failed call to Python reaches the page, for every project's client and routes.

// Python's error body, like {"detail": "No pending save with this key. Ask again."}
export const PythonError = z.object({ detail: z.string() });

// Python answered 503: the database or a model is down. `message` is Python's text for the user, and it is safe to show.
class PythonUnavailable extends Error {}

// For a client: turn a failed answer into an error. Only a 503 keeps its message.
export async function failed(response: Response, path: string): Promise<never> {
  if (response.status === 503) {
    const body = PythonError.safeParse(await response.json().catch(() => null));
    if (body.success) throw new PythonUnavailable(body.data.detail);
  }
  throw new Error(`Python service answered ${response.status} on ${path}`);
}

// For a route: 503 with Python's message, or 502 with the route's own text for any other failure.
export function sendFailure(res: ExpressResponse, error: unknown, fallback: string): void {
  console.error(error);
  if (error instanceof PythonUnavailable) res.status(503).json({ error: error.message });
  else res.status(502).json({ error: fallback });
}

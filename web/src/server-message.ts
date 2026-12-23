// When the database or a model is down (503), or a call ran out of time (504), the TS API says what to do. The pages show that text.
// Any other failure keeps the page's own text.

class Unavailable extends Error {}

// For an api.ts: the error to throw for a failed answer.
export async function failure(response: Response, fallback: string): Promise<Error> {
  if (response.status === 503 || response.status === 504) {
    const body: { error?: unknown } | null = await response.json().catch(() => null);
    if (typeof body?.error === "string") return new Unavailable(body.error);
  }
  return new Error(fallback);
}

// For a component with its own text: the server's message if there is one.
export function messageFor(error: unknown, fallback: string): string {
  return error instanceof Unavailable ? error.message : fallback;
}

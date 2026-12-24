import type { Request, Response as ExpressResponse } from "express";
import { z } from "zod";
import { READ_TIMEOUT_MS } from "./config.js";
import { callPython } from "./python.js";
import { failed, sendFailure } from "./python-errors.js";

// Deleting one saved thing by its id: the same on both sides for every project.

const PathId = z.coerce.number().int().min(1);

// For a client: false when it isn't this user's, or is already gone.
export async function deleteInPython(path: string): Promise<boolean> {
  const response = await callPython(path, { method: "DELETE", signal: AbortSignal.timeout(READ_TIMEOUT_MS) });
  if (response.status === 404) return false;
  if (!response.ok) return failed(response, path);
  return true;
}

// For a route: 204 when it is deleted.
export function deleteRoute(what: "document" | "note" | "fact", remove: (id: number) => Promise<boolean>) {
  return async (req: Request, res: ExpressResponse): Promise<void> => {
    const id = PathId.safeParse(req.params.id);
    if (!id.success) {
      res.status(400).json({ error: `Invalid ${what} id.` });
      return;
    }
    try {
      if (await remove(id.data)) res.status(204).end();
      else res.status(404).json({ error: `${what[0].toUpperCase()}${what.slice(1)} not found.` });
    } catch (error) {
      sendFailure(res, error, `Deleting this ${what} failed. Try again.`);
    }
  };
}

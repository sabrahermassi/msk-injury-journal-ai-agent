import { Router } from "express";
import { deleteRoute } from "../delete-route.js";
import { sendFailure } from "../python-errors.js";
import { NoteFieldsRequest, NoteRequest } from "./schemas.js";
import type { AskNotesClient } from "./python-client.js";

// GET /api/notes/:id is one full note, for a citation. POST /api/notes saves a note, PUT /api/notes/:id/fields corrects its
// fields and DELETE /api/notes/:id deletes it. Questions go through the agent.
export function askNotesRoutes(python: AskNotesClient): Router {
  const router = Router();

  router.get("/api/notes/:id", async (req, res) => {
    const id = Number(req.params.id);
    if (!Number.isInteger(id) || id < 1) {
      res.status(400).json({ error: "Invalid note id." });
      return;
    }
    try {
      const note = await python.note(id);
      if (note === null) {
        res.status(404).json({ error: "Note not found." });
        return;
      }
      res.json(note);
    } catch (error) {
      sendFailure(res, error, "The notes service is not available.");
    }
  });

  router.post("/api/notes", async (req, res) => {
    const parsed = NoteRequest.safeParse(req.body);
    if (!parsed.success) {
      res.status(400).json({ error: "Invalid note.", issues: parsed.error.issues });
      return;
    }
    try {
      res.json(await python.save(parsed.data));
    } catch (error) {
      const tooSlow = "Saving this note took too long. It may still finish. You can try again: the same note is not saved twice.";
      sendFailure(res, error, "Saving failed. Is the AI service running?", tooSlow);
    }
  });

  router.put("/api/notes/:id/fields", async (req, res) => {
    const id = Number(req.params.id);
    const parsed = NoteFieldsRequest.safeParse(req.body);
    if (!Number.isInteger(id) || id < 1 || !parsed.success) {
      res.status(400).json({ error: "Invalid note id or fields." });
      return;
    }
    try {
      const note = await python.fixFields(id, parsed.data);
      if (note === null) {
        res.status(404).json({ error: "Note not found." });
        return;
      }
      res.json(note);
    } catch (error) {
      sendFailure(res, error, "The notes service is not available.");
    }
  });

  router.delete("/api/notes/:id", deleteRoute("note", (id) => python.remove(id)));

  return router;
}

import { Router } from "express";
import { sendFailure } from "../python-errors.js";
import { HighlightsRequest, JournalRequest, SummaryQuery } from "./schemas.js";
import type { JournalClient } from "./python-client.js";

// Project 4.1 routes: /api/journal, /api/journal/body-parts, /api/journal/timeline, /api/journal/summary and /api/journal/summary/highlights. They replace Project 1's /api/search
// and /api/body-parts, which read the old JSON file instead of the Postgres notes.
export function journalRoutes(python: JournalClient): Router {
  const router = Router();

  router.get("/api/journal/body-parts", async (_req, res) => {
    try {
      res.json(await python.bodyParts());
    } catch (error) {
      sendFailure(res, error, "The journal service is not available.");
    }
  });

  router.get("/api/journal/timeline", async (_req, res) => {
    try {
      res.json(await python.timeline());
    } catch (error) {
      sendFailure(res, error, "The journal service is not available.");
    }
  });

  router.get("/api/journal/summary", async (req, res) => {
    const parsed = SummaryQuery.safeParse({ date_from: req.query.date_from, date_to: req.query.date_to });
    if (!parsed.success) {
      res.status(400).json({ error: "Invalid dates.", issues: parsed.error.issues });
      return;
    }
    try {
      res.json(await python.summary(parsed.data));
    } catch (error) {
      sendFailure(res, error, "The journal service is not available.");
    }
  });

  router.post("/api/journal/summary/highlights", async (req, res) => {
    const parsed = HighlightsRequest.safeParse(req.body);
    if (!parsed.success) {
      res.status(400).json({ error: "Invalid injury or dates.", issues: parsed.error.issues });
      return;
    }
    try {
      res.json(await python.highlights(parsed.data));
    } catch (error) {
      const text = "The highlights could not be made right now. Try again.";
      sendFailure(res, error, text, text);
    }
  });

  router.post("/api/journal", async (req, res) => {
    const parsed = JournalRequest.safeParse(req.body);
    if (!parsed.success) {
      res.status(400).json({ error: "Invalid filters.", issues: parsed.error.issues });
      return;
    }
    try {
      res.json(await python.notes(parsed.data));
    } catch (error) {
      sendFailure(res, error, "The journal service is not available.");
    }
  });

  return router;
}

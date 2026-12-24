import { Router, type Response } from "express";
import { AgentEvent, AgentRequest, ConfirmRequest, ConfirmResult } from "./schemas.js";
import { deleteRoute } from "../delete-route.js";
import { refusedNoSession } from "../python.js";
import { PythonError, ranOutOfTime, sendFailure, streamFailure, TOO_SLOW } from "../python-errors.js";
import type { AgentClient } from "./python-client.js";

// The 200 waits for the first event, because Python may first say that this browser is not logged in.
function startStream(res: Response): void {
  if (res.headersSent) return;
  res.writeHead(200, {
    "Content-Type": "text/event-stream",
    "Cache-Control": "no-cache",
    Connection: "keep-alive",
  });
}

function send(res: Response, event: AgentEvent): void {
  startStream(res);
  res.write(`data: ${JSON.stringify(event)}\n\n`);
}

// /api/agent/stream (the live trace), /api/agent/confirm, and /api/facts (list and delete what the agent remembers).
export function agentRoutes(python: AgentClient): Router {
  const router = Router();

  router.post("/api/agent/stream", async (req, res) => {
    const parsed = AgentRequest.safeParse(req.body);
    if (!parsed.success) {
      res.status(400).json({ error: "Invalid question.", issues: parsed.error.issues });
      return;
    }
    const controller = new AbortController();
    res.on("close", () => controller.abort());

    try {
      for await (const raw of python.stream(parsed.data, controller.signal)) {
        const event = AgentEvent.safeParse(raw); // check every event from Python
        if (!event.success) {
          send(res, { type: "error", message: "The AI service sent something unexpected." });
          break;
        }
        send(res, event.data);
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        if (refusedNoSession(res, error)) return;
        console.error(error);
        send(res, { type: "error", message: streamFailure(error, "Connection to the AI service was lost.") });
      }
    }
    startStream(res);
    res.end();
  });

  router.post("/api/agent/confirm", async (req, res) => {
    const parsed = ConfirmRequest.safeParse(req.body);
    if (!parsed.success) {
      res.status(400).json({ error: "Invalid confirmation.", issues: parsed.error.issues });
      return;
    }
    try {
      const answer = await python.confirm(parsed.data);
      if (answer.status === 200) {
        const result = ConfirmResult.safeParse(answer.body);
        if (result.success) {
          res.json(result.data);
          return;
        }
      } else if (answer.status === 404 || answer.status === 503) {
        // 404: nothing pending with this key. 503: the save failed; Confirm again retries the same key.
        const detail = PythonError.safeParse(answer.body);
        res.status(answer.status).json({ error: detail.success ? detail.data.detail : "Saving failed. Try again." });
        return;
      }
      res.status(502).json({ error: "The AI service sent something unexpected." });
    } catch (error) {
      if (refusedNoSession(res, error)) return;
      console.error(error);
      if (ranOutOfTime(error)) {
        // Python may still finish the save, and then it forgets the key: Confirm again would get a 404 for a note that was saved.
        const maybeSaved = "This may still have been saved. Check your journal before you try again.";
        res.status(504).json({ error: parsed.data.decision === "confirm" ? maybeSaved : TOO_SLOW });
        return;
      }
      res.status(502).json({ error: "The AI service is not available." });
    }
  });

  router.get("/api/facts", async (_req, res) => {
    try {
      res.json(await python.facts());
    } catch (error) {
      sendFailure(res, error, "The AI service is not available.");
    }
  });

  router.delete("/api/facts/:id", deleteRoute("fact", (id) => python.forgetFact(id)));

  return router;
}

import express, { type NextFunction, type Request, type Response } from "express";
import { allowedCallersOnly } from "./allowed-callers.js";
import { askNotesRoutes } from "./ask-notes/routes.js";
import { authRoutes } from "./auth/routes.js";
import type { AuthClient } from "./auth/python-client.js";
import { agentRoutes } from "./agent/routes.js";
import type { AgentClient } from "./agent/python-client.js";
import type { AskNotesClient } from "./ask-notes/python-client.js";
import { documentsRoutes } from "./documents/routes.js";
import type { DocumentsClient } from "./documents/python-client.js";
import { journalRoutes } from "./journal/routes.js";
import type { JournalClient } from "./journal/python-client.js";
import { withSession } from "./python.js";
import { privateAnswers } from "./response-headers.js";

// The Python clients each project needs. Tests pass fakes.
export type Clients = {
  auth?: AuthClient;
  journal?: JournalClient;
  askNotes?: AskNotesClient;
  agent?: AgentClient;
  documents?: DocumentsClient;
};

// A body that express.json() refused. Without this, Express answers its own HTML error page.
// The error is not logged: its text quotes the body, which can be a note.
function badBody(error: unknown, _req: Request, res: Response, next: NextFunction): void {
  const type = (error as { type?: unknown } | null)?.type;
  if (type === "entity.parse.failed") res.status(400).json({ error: "The request is not valid JSON." });
  else if (type === "entity.too.large") res.status(413).json({ error: "The request is too large." });
  else next(error);
}

// One TS API for every project: each project adds its own routes here.
export function createApp(clients: Clients) {
  const app = express();
  app.use(privateAnswers); // first, so a refusal has the headers too
  app.use(allowedCallersOnly); // before express.json(), so a foreign website is refused before its body is read
  app.use(express.json());
  app.use(badBody);
  app.use(withSession);
  if (clients.auth) app.use(authRoutes(clients.auth));
  if (clients.journal) app.use(journalRoutes(clients.journal));
  if (clients.askNotes) app.use(askNotesRoutes(clients.askNotes));
  if (clients.agent) app.use(agentRoutes(clients.agent));
  if (clients.documents) app.use(documentsRoutes(clients.documents));
  return app;
}

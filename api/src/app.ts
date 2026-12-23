import express from "express";
import { allowedCallersOnly } from "./allowed-callers.js";
import { askNotesRoutes } from "./ask-notes/routes.js";
import { agentRoutes } from "./agent/routes.js";
import type { AgentClient } from "./agent/python-client.js";
import type { AskNotesClient } from "./ask-notes/python-client.js";
import { documentsRoutes } from "./documents/routes.js";
import type { DocumentsClient } from "./documents/python-client.js";
import { journalRoutes } from "./journal/routes.js";
import type { JournalClient } from "./journal/python-client.js";

// The Python clients each project needs. Tests pass fakes.
export type Clients = {
  journal?: JournalClient;
  askNotes?: AskNotesClient;
  agent?: AgentClient;
  documents?: DocumentsClient;
};

// One TS API for every project: each project adds its own routes here.
export function createApp(clients: Clients) {
  const app = express();
  app.use(allowedCallersOnly); // before express.json(), so a foreign website is refused before its body is read
  app.use(express.json());
  if (clients.journal) app.use(journalRoutes(clients.journal));
  if (clients.askNotes) app.use(askNotesRoutes(clients.askNotes));
  if (clients.agent) app.use(agentRoutes(clients.agent));
  if (clients.documents) app.use(documentsRoutes(clients.documents));
  return app;
}

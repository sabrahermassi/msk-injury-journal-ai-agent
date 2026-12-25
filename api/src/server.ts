import { createApp } from "./app.js";
import { authClient } from "./auth/python-client.js";
import { askNotesClient } from "./ask-notes/python-client.js";
import { agentClient } from "./agent/python-client.js";
import { documentsClient } from "./documents/python-client.js";
import { HOST, PORT } from "./config.js";
import { journalClient } from "./journal/python-client.js";

const clients = { auth: authClient, journal: journalClient, askNotes: askNotesClient, agent: agentClient, documents: documentsClient };
createApp(clients).listen(PORT, HOST, () => {
  console.log(`TS API running on http://${HOST}:${PORT}`);
});

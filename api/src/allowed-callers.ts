import type { RequestHandler } from "express";
import { ALLOWED_HOSTS, ALLOWED_ORIGINS } from "./config.js";

// Who may call this API (D25 in docs/redesign/threat-model.md). There is no login, and binding to 127.0.0.1 stops
// other devices, not a web page open in the user's own browser. A page's script can't change these two headers:
// - Host: the name the browser used. With DNS rebinding a foreign name points at this computer, but Host still says the foreign name.
// - Origin: the page that sent the request. No Origin is served: a plain GET from the app's own page has none.
// The Python service makes the same check (app/core/allowed_callers.py).

const HOST_REFUSED = "Refused: this address is not in the allowed list. Open the app on localhost, or add the name to ALLOWED_HOSTS.";
const ORIGIN_REFUSED = "Refused: this website may not call the service. Use the app's own page, or add its address to ALLOWED_ORIGINS.";

// The name without the port: "localhost:3000" and "localhost" are the same host. "[::1]:3000" is "[::1]".
function hostName(host: string): string {
  const name = host.trim().toLowerCase();
  return name.startsWith("[") ? name.slice(0, name.indexOf("]") + 1) : name.split(":", 1)[0];
}

const hosts = new Set(ALLOWED_HOSTS.map(hostName));
const origins = new Set(ALLOWED_ORIGINS);

export const allowedCallersOnly: RequestHandler = (req, res, next) => {
  if (!hosts.has(hostName(req.headers.host ?? ""))) {
    res.status(403).json({ error: HOST_REFUSED });
    return;
  }
  const origin = req.headers.origin;
  if (origin !== undefined && !origins.has(origin.toLowerCase())) {
    res.status(403).json({ error: ORIGIN_REFUSED });
    return;
  }
  next();
};

import type { RequestHandler } from "express";
import { ALLOWED_HOSTS, ALLOWED_ORIGINS } from "./config.js";

// A web page in the user's browser can reach 127.0.0.1, but its script can't change Host or Origin (threat-model.md, D25).
// A plain GET from the app's own page has no Origin, so a read without one is served. Python serves a write without one too.

const HOST_REFUSED = "Refused: this address is not in the allowed list. Open the app on localhost, or add the name to ALLOWED_HOSTS.";
const ORIGIN_REFUSED = "Refused: this website may not call the service. Use the app's own page, or add its address to ALLOWED_ORIGINS.";

const NO_ORIGIN = "Refused: this request does not say which page it comes from. Use the app's own page.";
const READS = new Set(["GET", "HEAD", "OPTIONS"]);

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
  if (origin === undefined && !READS.has(req.method)) {
    res.status(403).json({ error: NO_ORIGIN });
    return;
  }
  next();
};

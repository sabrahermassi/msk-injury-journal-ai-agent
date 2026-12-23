// Only this computer by default, because there is no login. API_HOST=0.0.0.0 would open the API to the whole network.
// A blank API_HOST counts as not set: Node treats listen(port, "") as "all interfaces".
export const HOST = process.env.API_HOST?.trim() || "127.0.0.1";
export const PORT = Number(process.env.PORT ?? 3000);

// A comma-separated setting. Empty, blank or only commas means the default, never "allow everything".
function fromSetting(value: string | undefined, fallback: string[]): string[] {
  const values = (value ?? "").split(",").map((item) => item.trim().toLowerCase()).filter(Boolean);
  return values.length > 0 ? values : fallback;
}

// Who may call this API (allowed-callers.ts). The Python service reads the same two settings, with the same defaults.
export const ALLOWED_HOSTS = fromSetting(process.env.ALLOWED_HOSTS, ["localhost", "127.0.0.1"]);
export const ALLOWED_ORIGINS = fromSetting(process.env.ALLOWED_ORIGINS, ["http://localhost:5173", "http://127.0.0.1:5173"]);

// The upload does everything in one request. 120 s: system-design.md's 2 minutes for 50 pages, about 15 times a 39-page fake PDF
// (8.2 s), because one model call alone may wait 60 s and retry once.
export const DOCUMENT_UPLOAD_TIMEOUT_MS = 120_000;
export const MAX_UPLOAD_BYTES = 10 * 1024 * 1024; // the same 10 MB as Python's check

// "Show treatments and effects" makes one model call, and a second if no quote passed the check.
// 10 notes of double length took 11 to 14 s a call. 90 s leaves room for one slow call (up to 60 s), under the upload's 120 s.
export const HIGHLIGHTS_TIMEOUT_MS = 90_000;

// How long the other calls to Python may take. Without a limit, a stuck Python service leaves the page waiting for minutes.
// Plain reads and field fixes: only the database works, and it answers in well under a second.
export const READ_TIMEOUT_MS = 30_000;
// Journal text search embeds the text first: one model call may wait 60 s and is tried twice, and the search itself comes after.
export const JOURNAL_SEARCH_TIMEOUT_MS = 130_000;
// Saving a note, and Confirm: two model calls (read the fields, then embed). This leaves room for one of them to be slow twice.
// Python may still finish after it, so the message says so.
export const SAVE_TIMEOUT_MS = 180_000;

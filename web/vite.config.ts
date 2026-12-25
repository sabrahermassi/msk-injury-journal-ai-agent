import { createHash } from "node:crypto";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Only the app's own files run, and no page may frame the app: a hidden frame turns a click meant for that page into a Delete.
function headers(scripts: string, styles: string) {
  const policy = [
    "default-src 'self'", `script-src ${scripts}`, `style-src ${styles}`, "img-src 'self' data:", "font-src 'self' data:",
    "object-src 'none'", "base-uri 'none'", "form-action 'self'", "frame-ancestors 'none'",
  ];
  return { "Content-Security-Policy": policy.join("; "), "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer" };
}

// `npm run dev` puts one script (React's fast refresh, allowed by its hash) and the styles inside the page. The build does not.
const refresh = createHash("sha256").update(react.preambleCode.replace("__BASE__", "/")).digest("base64");

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    headers: headers(`'self' 'sha256-${refresh}'`, "'self' 'unsafe-inline'"),
    // Calls to /api/... go to the TS API, so the browser only talks to one address (no CORS).
    proxy: {
      "/api": "http://127.0.0.1:3000", // the TS API listens on 127.0.0.1 only, so the proxy goes there too
    },
  },
  preview: { headers: headers("'self'", "'self'") },
});

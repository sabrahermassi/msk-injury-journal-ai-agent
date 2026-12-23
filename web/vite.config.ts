import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    // No page may frame the app: a hidden frame turns a click meant for that page into a Delete or a Confirm.
    headers: { "Content-Security-Policy": "frame-ancestors 'none'" },
    // Calls to /api/... go to the TS API, so the browser only talks to one address (no CORS).
    proxy: {
      "/api": "http://127.0.0.1:3000", // the TS API listens on 127.0.0.1 only, so the proxy goes there too
    },
  },
});

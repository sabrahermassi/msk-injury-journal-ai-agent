import type { RequestHandler } from "express";

// On every answer, refusals and PDFs too: health data must not stay in the browser's cache after a log out.
export const privateAnswers: RequestHandler = (_req, res, next) => {
  res.set({ "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer" });
  next();
};

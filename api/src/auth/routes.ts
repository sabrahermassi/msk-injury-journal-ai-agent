import { Router, type CookieOptions, type Request, type Response } from "express";
import type { z } from "zod";
import { SESSION_COOKIE } from "../python.js";
import { sendFailure } from "../python-errors.js";
import { AccountRefused, BadEmail, type AuthClient } from "./python-client.js";
import { DeleteAccountRequest, InviteRequest, LogInRequest, REFUSALS, ResetRequest } from "./schemas.js";

const NOT_AVAILABLE = "The AI service is not available. Try again.";
const COOKIE_DAYS = 30; // Python ends every session by then, and sooner when it is not used

// Safari keeps no Secure cookie from http://localhost, so only the app's own page there gets one without it.
// The Origin was checked against the allowed list before this (allowed-callers.ts), and a write always has one.
const LOCAL_PAGE = /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/i;

function cookieOptions(req: Request): CookieOptions {
  return { httpOnly: true, secure: !LOCAL_PAGE.test(req.headers.origin ?? ""), sameSite: "lax", path: "/" };
}

function refused(res: Response, error: unknown): void {
  if (error instanceof AccountRefused) res.status(REFUSALS[error.code]).json({ error: error.refusal, code: error.code });
  else if (error instanceof BadEmail) res.status(400).json({ error: "Enter an email address, like name@example.com." });
  else sendFailure(res, error, NOT_AVAILABLE);
}

// /api/auth: log in, log out, log out everywhere, who am I, the invite and reset links. And /api/account/delete.
export function authRoutes(python: AuthClient): Router {
  const router = Router();

  // A log in and an accepted invite both end with a new session in the cookie, whatever cookie the browser brought.
  function startSession<T>(schema: z.ZodType<T>, start: (body: T) => Promise<string>) {
    return async (req: Request, res: Response): Promise<void> => {
      const parsed = schema.safeParse(req.body);
      if (!parsed.success) {
        res.status(400).json({ error: "Invalid email or password." });
        return;
      }
      try {
        const id = await start(parsed.data);
        res.cookie(SESSION_COOKIE, id, { ...cookieOptions(req), maxAge: COOKIE_DAYS * 24 * 60 * 60 * 1000 });
        res.status(204).end();
      } catch (error) {
        refused(res, error);
      }
    };
  }

  router.post("/api/auth/login", startSession(LogInRequest, (body) => python.logIn(body)));
  router.post("/api/auth/invite", startSession(InviteRequest, (body) => python.acceptInvite(body)));

  router.post("/api/auth/reset", async (req, res) => {
    const parsed = ResetRequest.safeParse(req.body);
    if (!parsed.success) {
      res.status(400).json({ error: "Invalid password." });
      return;
    }
    try {
      await python.resetPassword(parsed.data);
      res.status(204).end();
    } catch (error) {
      refused(res, error);
    }
  });

  // The cookie goes only once Python has ended the session: an error must not look like a log out.
  const logOut = (everywhere: boolean) => async (req: Request, res: Response): Promise<void> => {
    try {
      await python.logOut(everywhere);
      res.clearCookie(SESSION_COOKIE, cookieOptions(req)).status(204).end();
    } catch (error) {
      sendFailure(res, error, NOT_AVAILABLE);
    }
  };
  router.post("/api/auth/logout", logOut(false));
  router.post("/api/auth/logout-all", logOut(true));

  router.post("/api/account/delete", async (req, res) => {
    const parsed = DeleteAccountRequest.safeParse(req.body);
    if (!parsed.success) {
      res.status(400).json({ error: "Invalid password." });
      return;
    }
    try {
      await python.deleteAccount(parsed.data.password);
      res.clearCookie(SESSION_COOKIE, cookieOptions(req)).status(204).end();
    } catch (error) {
      refused(res, error);
    }
  });

  router.get("/api/auth/me", async (_req, res) => {
    try {
      res.json(await python.me());
    } catch (error) {
      sendFailure(res, error, NOT_AVAILABLE);
    }
  });

  return router;
}

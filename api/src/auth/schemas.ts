import { z } from "zod";

// Postgres text can't hold the NUL character, and Python refuses a longer field: see tests/python-contract.test.ts.
const field = z.string().max(2000).refine((text) => !text.includes("\u0000"), "must not contain NUL");

// What React sends to POST /api/auth/login, /invite and /reset. The password is sent as typed (no trim).
export const LogInRequest = z.object({ email: field, password: field }).strict();
export type LogInRequest = z.infer<typeof LogInRequest>;

export const InviteRequest = z.object({ code: field, email: field, password: field }).strict();
export type InviteRequest = z.infer<typeof InviteRequest>;

export const ResetRequest = z.object({ code: field, password: field }).strict();
export type ResetRequest = z.infer<typeof ResetRequest>;

export const DeleteAccountRequest = z.object({ password: field }).strict();
export type DeleteAccountRequest = z.infer<typeof DeleteAccountRequest>;

// Python's answer to a log in and an accepted invite. The id goes into the cookie, never into a body or a log.
export const SessionStarted = z.object({ session_id: z.string().regex(/^[\w-]{1,200}$/) });

export const Me = z.object({ email: z.string().nullable() });
export type Me = z.infer<typeof Me>;

// Python's refusals the page shows, each with its status.
export const REFUSALS = { bad_login: 401, bad_link: 400, email_in_use: 409, weak_password: 422, wrong_password: 403, file_not_deleted: 503 } as const;
export type RefusalCode = keyof typeof REFUSALS;

export const PythonRefusal = z.object({
  detail: z.object({ code: z.enum(Object.keys(REFUSALS) as [RefusalCode, ...RefusalCode[]]), message: z.string() }),
});

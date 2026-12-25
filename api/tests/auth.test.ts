import request from "supertest";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createApp } from "../src/app.js";
import { authClient } from "../src/auth/python-client.js";
import { fromPage } from "./from-page.js";

// The real client and routes, with a fake Python behind fetch.
const app = createApp({ auth: authClient });
const ID = "new-session_ID-123";
const PASSWORD = "correct horse battery";
const LOGIN = { email: "a@example.com", password: PASSWORD };

let sent: { path: string; body: unknown; session: string | null }[];
let logged: ReturnType<typeof vi.spyOn>;

function pythonAnswers(status: number, body: string | object | null): void {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    sent.push({ path: new URL(url).pathname, body: init.body ? JSON.parse(String(init.body)) : null, session: new Headers(init.headers).get("X-Session-Id") });
    return new Response(body === null || typeof body === "string" ? body : JSON.stringify(body), { status });
  }));
}

beforeEach(() => {
  sent = [];
  logged = vi.spyOn(console, "error").mockImplementation(() => undefined);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

describe.each([
  ["login", LOGIN],
  ["invite", { ...LOGIN, code: "the-code" }],
])("A session started by /api/auth/%s", (route, body) => {
  it("goes into the cookie, and never into the body", async () => {
    pythonAnswers(200, { session_id: ID });
    const response = await fromPage(app).post(`/api/auth/${route}`).set("Cookie", "session=planted").send(body);
    expect(response.status).toBe(204);
    expect(response.text).toBe("");
    const [cookie, ...more] = response.headers["set-cookie"];
    expect(more).toEqual([]);
    expect(cookie).toMatch(/^session=new-session_ID-123; Max-Age=2592000; Path=\/; Expires=[^;]+; HttpOnly; SameSite=Lax$/);
    expect(sent).toEqual([{ path: `/auth/${route}`, body, session: "planted" }]);
  });

  it("sets no cookie and logs no session id when Python's answer is odd", async () => {
    for (const odd of [`{"session_id": "${ID}`, { session_id: `${ID}; Domain=evil.example` }]) {
      pythonAnswers(200, odd);
      const response = await fromPage(app).post(`/api/auth/${route}`).send(body);
      expect(response.status).toBe(502);
      expect(response.headers["set-cookie"]).toBeUndefined();
    }
    expect(logged).toHaveBeenCalled();
    expect(logged.mock.calls.flat().map(String).join()).not.toContain(ID);
  });
});

describe("The Secure flag", () => {
  it.each([
    ["http://localhost:5173", false],
    ["http://127.0.0.1:5173", false],
    ["https://journal.example.com", true],
    ["http://journal.example.com", true],
    ["http://localhost.example.com", true],
  ])("of a cookie for %s is %s", async (origin, secure) => {
    vi.stubEnv("ALLOWED_ORIGINS", origin);
    vi.resetModules(); // the setting is read when the files are loaded
    const { createApp: create } = await import("../src/app.js");
    const logIn = vi.fn(async () => ID);
    const auth = { ...authClient, logIn };
    const response = await request(create({ auth })).post("/api/auth/login").set("Origin", origin).send(LOGIN);
    expect(response.status).toBe(204);
    expect(/; Secure/.test(response.headers["set-cookie"][0])).toBe(secure);
  });
});

describe("A refusal from Python", () => {
  it.each([
    ["login", LOGIN, 401, "bad_login"],
    ["invite", { ...LOGIN, code: "x" }, 400, "bad_link"],
    ["invite", { ...LOGIN, code: "x" }, 409, "email_in_use"],
    ["invite", { ...LOGIN, code: "x" }, 422, "weak_password"],
    ["reset", { code: "x", password: PASSWORD }, 400, "bad_link"],
    ["reset", { code: "x", password: PASSWORD }, 422, "weak_password"],
  ])("on %s reaches the page with its text (%#)", async (route, body, status, code) => {
    pythonAnswers(status, { detail: { code, message: "What to do next." } });
    const response = await fromPage(app).post(`/api/auth/${route}`).send(body);
    expect(response.status).toBe(status);
    expect(response.body).toEqual({ error: "What to do next.", code });
    expect(response.headers["set-cookie"]).toBeUndefined();
  });

  it("of an email that can't be one says so", async () => {
    pythonAnswers(422, { detail: [{ loc: ["body", "email"], msg: "secret" }] });
    const response = await fromPage(app).post("/api/auth/invite").send({ code: "x", email: "nobody", password: PASSWORD });
    expect(response.status).toBe(400);
    expect(response.body).toEqual({ error: "Enter an email address, like name@example.com." });
  });

  it("with the database down is a 503 with Python's text", async () => {
    pythonAnswers(503, { detail: "The journal is unavailable." });
    const response = await fromPage(app).post("/api/auth/login").send(LOGIN);
    expect(response.status).toBe(503);
    expect(response.body).toEqual({ error: "The journal is unavailable." });
  });
});

describe("A body the account routes refuse", () => {
  it.each([
    ["login", { email: "a@example.com" }],
    ["login", { ...LOGIN, user_id: "demo" }],
    ["login", { ...LOGIN, password: "a\u0000b" }],
    ["invite", LOGIN],
    ["invite", { ...LOGIN, code: "x".repeat(2001) }],
    ["reset", { code: "x" }],
  ])("on %s never reaches Python, and is not repeated (%#)", async (route, body) => {
    pythonAnswers(200, { session_id: ID });
    const response = await fromPage(app).post(`/api/auth/${route}`).send(body);
    expect(response.status).toBe(400);
    expect(sent).toEqual([]);
    expect(response.text).not.toContain("example.com");
  });
});

describe("Log out", () => {
  it.each(["logout", "logout-all"])("%s ends the session in Python, then clears the cookie", async (route) => {
    pythonAnswers(204, null);
    const response = await fromPage(app).post(`/api/auth/${route}`).set("Cookie", `session=${ID}`);
    expect(response.status).toBe(204);
    expect(response.headers["set-cookie"][0]).toMatch(/^session=; Path=\/; Expires=Thu, 01 Jan 1970/);
    expect(sent).toEqual([{ path: `/auth/${route}`, body: null, session: ID }]);
  });

  it("keeps the cookie when Python could not end the session", async () => {
    pythonAnswers(500, "boom");
    const response = await fromPage(app).post("/api/auth/logout").set("Cookie", `session=${ID}`);
    expect(response.status).toBe(502);
    expect(response.headers["set-cookie"]).toBeUndefined();
  });
});

describe("Choosing a new password, and who am I", () => {
  it("a reset answers 204 and starts no session", async () => {
    pythonAnswers(204, null);
    const response = await fromPage(app).post("/api/auth/reset").send({ code: "x", password: PASSWORD });
    expect(response.status).toBe(204);
    expect(response.headers["set-cookie"]).toBeUndefined();
  });

  it("who am I answers the email only", async () => {
    pythonAnswers(200, { email: "a@example.com", id: "secret" });
    expect((await fromPage(app).get("/api/auth/me")).body).toEqual({ email: "a@example.com" });
  });
});

describe("Delete my account", () => {
  const remove = () => fromPage(app).post("/api/account/delete").set("Cookie", `session=${ID}`).send({ password: PASSWORD });

  it("sends the password with the session, then clears the cookie", async () => {
    pythonAnswers(204, null);
    const response = await remove();
    expect(response.status).toBe(204);
    expect(response.headers["set-cookie"][0]).toMatch(/^session=; Path=\/; Expires=Thu, 01 Jan 1970/);
    expect(sent).toEqual([{ path: "/account/delete", body: { password: PASSWORD }, session: ID }]);
  });

  it.each([
    [403, "wrong_password"],
    [401, "no_session"],
    [503, "file_not_deleted"],
  ])("keeps the cookie on a %i", async (status, code) => {
    pythonAnswers(status, { detail: { code, message: "What to do next." } });
    const response = await remove();
    expect(response.status).toBe(status);
    expect(response.headers["set-cookie"]).toBeUndefined();
  });

  it("refuses any other field", async () => {
    pythonAnswers(204, null);
    const response = await fromPage(app).post("/api/account/delete").send({ password: PASSWORD, user_id: "demo" });
    expect(response.status).toBe(400);
    expect(sent).toEqual([]);
  });
});

import type { Express } from "express";
import request from "supertest";

// A request the way the app's own page sends it: a write without an Origin is refused.
export const fromPage = (app: Express) => request.agent(app).set("Origin", "http://localhost:5173");

import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { z } from "zod";
import { AgentRequest, ConfirmRequest } from "../src/agent/schemas.js";
import { DeleteAccountRequest, InviteRequest, LogInRequest, ResetRequest } from "../src/auth/schemas.js";
import { DocumentFieldsRequest } from "../src/documents/schemas.js";
import { NoteFieldsRequest, NoteRequest } from "../src/ask-notes/schemas.js";
import { HighlightsRequest, JournalRequest } from "../src/journal/schemas.js";

// Every body Zod accepts must pass Python's model too: otherwise a user's mistake shows as a 502 "not available".
// `uv run python -m app.core.contract` writes python-requests.json, and a Python test keeps it current.

type Schema = { [key: string]: any };

const python: Record<string, Schema> = JSON.parse(
  readFileSync(new URL("./python-requests.json", import.meta.url), "utf-8"),
);

const FORWARDED: Record<string, z.ZodType> = { DeleteAccountRequest, LogInRequest, InviteRequest, ResetRequest, JournalRequest, HighlightsRequest, NoteRequest, NoteFieldsRequest, DocumentFieldsRequest, AgentRequest, ConfirmRequest };

/** Follow a $ref into $defs, and from "X or null" keep X (written as anyOf, or as a type list like ["string", "null"]). */
function resolve(node: Schema, defs: Schema): Schema {
  if (node.$ref) return resolve(defs[node.$ref.split("/").pop()], defs);
  if (Array.isArray(node.type)) return { ...node, type: node.type.find((type: string) => type !== "null") };
  if (node.anyOf) return resolve(node.anyOf.find((option: Schema) => option.type !== "null") ?? {}, defs);
  return node;
}

const atMost = (zod: number | undefined, py: number | undefined) => py === undefined || (zod !== undefined && zod <= py);
const atLeast = (zod: number | undefined, py: number | undefined) =>
  py === undefined || (zod !== undefined && zod >= py);

/** Zod may be stricter: an integer is fine where Python takes any number, never the other way round. */
const typeFits = (zod: string | undefined, py: string | undefined) =>
  py === undefined || zod === py || (zod === "integer" && py === "number");

/** Where a body Zod accepts could fail Python: unknown fields, missing required fields, a looser type,
 * enum values Python doesn't allow, looser limits. */
function mismatches(path: string, zodNode: Schema, pyNode: Schema, zodDefs: Schema, pyDefs: Schema): string[] {
  const zod = resolve(zodNode, zodDefs);
  const py = resolve(pyNode, pyDefs);
  const found: string[] = [];
  if (!typeFits(zod.type, py.type)) found.push(`${path}: Zod type ${zod.type ?? "any"}, Python needs ${py.type}`);
  if (py.enum) {
    const extra = (zod.enum ?? [null]).filter((value: unknown) => !py.enum.includes(value));
    if (extra.length) found.push(`${path}: Zod allows values Python rejects: ${zod.enum ? extra.join(", ") : "any"}`);
  }
  if (py.properties) {
    const zodProperties: Schema = zod.properties ?? {};
    for (const key of Object.keys(zodProperties)) {
      if (!(key in py.properties)) {
        if (py.additionalProperties === false) found.push(`${path}.${key}: Python rejects this unknown field`);
        continue;
      }
      found.push(...mismatches(`${path}.${key}`, zodProperties[key], py.properties[key], zodDefs, pyDefs));
    }
    for (const key of py.required ?? []) {
      if (!(zod.required ?? []).includes(key)) found.push(`${path}.${key}: required by Python, optional in Zod`);
    }
  }
  if (!atMost(zod.maxLength, py.maxLength)) found.push(`${path}: Zod max length must be <= ${py.maxLength}`);
  if (!atLeast(zod.minLength, py.minLength)) found.push(`${path}: Zod min length must be >= ${py.minLength}`);
  if (!atMost(zod.maxItems, py.maxItems)) found.push(`${path}: Zod max items must be <= ${py.maxItems}`);
  if (!atLeast(zod.minItems, py.minItems)) found.push(`${path}: Zod min items must be >= ${py.minItems}`);
  if (!atMost(zod.maximum, py.maximum)) found.push(`${path}: Zod maximum must be <= ${py.maximum}`);
  if (!atLeast(zod.minimum, py.minimum)) found.push(`${path}: Zod minimum must be >= ${py.minimum}`);
  return found;
}

function check(zodSchema: z.ZodType, pySchema: Schema): string[] {
  const zod = z.toJSONSchema(zodSchema, { io: "input" }) as Schema;
  return mismatches("body", zod, pySchema, zod.$defs ?? {}, pySchema.$defs ?? {});
}

describe("the bodies this API forwards pass Python's request models", () => {
  it("covers every forwarded schema", () => {
    expect(Object.keys(python).sort()).toEqual(Object.keys(FORWARDED).sort());
  });

  for (const [name, schema] of Object.entries(FORWARDED)) {
    it(name, () => {
      expect(check(schema, python[name])).toEqual([]);
    });
  }

  it("catches a number where Python needs an integer", () => {
    const loose = z.object({
      query: z.string().min(1).max(1000),
      filters: z.object({ min_severity: z.number().min(1).max(10).optional() }).optional(), // no .int()
    });
    expect(check(loose, python.JournalRequest)).toEqual([
      "body.filters.min_severity: Zod type number, Python needs integer",
    ]);
  });

  it("catches enum values Python doesn't allow, and a plain string where Python has an enum", () => {
    const base = { conversation_id: z.guid(), key: z.guid() };
    const extra = z.object({ ...base, decision: z.enum(["confirm", "cancel", "maybe"]) });
    const plain = z.object({ ...base, decision: z.string() });
    expect(check(extra, python.ConfirmRequest)).toEqual(["body.decision: Zod allows values Python rejects: maybe"]);
    expect(check(plain, python.ConfirmRequest)).toEqual(["body.decision: Zod allows values Python rejects: any"]);
  });

  it("allows a stricter Zod: an integer where Python takes any number, fewer enum values", () => {
    const py = {
      type: "object",
      properties: { x: { type: "number" }, mode: { type: "string", enum: ["a", "b"] } },
      required: ["x", "mode"],
    };
    expect(check(z.object({ x: z.number().int(), mode: z.enum(["a"]) }), py)).toEqual([]);
  });

  it("catches a field Python doesn't know and a missing limit", () => {
    const loose = z.object({ query: z.string().min(1), debug: z.boolean().optional() });
    expect(check(loose, python.JournalRequest)).toEqual([
      "body.query: Zod max length must be <= 1000",
      "body.debug: Python rejects this unknown field",
    ]);
  });
});

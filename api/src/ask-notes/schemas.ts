import { z } from "zod";

// Postgres text can't hold the NUL character: reject it here, before Python.
const noNul = (text: string) => !text.includes("\u0000");
// A real calendar date in YYYY-MM-DD: 2026-02-30 is rejected.
const isoDate = z.iso.date();

// Project 4.1, New entry: what React sends to POST /api/notes. Sent as typed (no trim): the same text
// always gives the same note. The same limits as Python: see tests/python-contract.test.ts.
export const NoteRequest = z
  .object({
    text: z
      .string()
      .min(1)
      .max(20_000)
      // Python's \S also counts U+0085 (NEXT LINE) as a space; JavaScript's \s doesn't.
      .refine((text) => /[^\s\u0085]/.test(text), "must not be only spaces")
      .refine(noNul, "must not contain NUL"),
  })
  .strict(); // like Python's StrictRequest: unknown keys are rejected
export type NoteRequest = z.infer<typeof NoteRequest>;

// What Python sends back after saving: created is false when the same note was already saved.
export const IngestResult = z.object({
  note_id: z.number().int(),
  chunks: z.number().int().min(0),
  created: z.boolean(),
});
export type IngestResult = z.infer<typeof IngestResult>;

// What React sends to PUT /api/notes/:id/fields: all three fields, null = unknown.
export const NoteFieldsRequest = z
  .object({
    body_part: z
      .string()
      .max(100)
      .refine(noNul, "must not contain NUL")
      .nullable(),
    severity: z.number().int().min(1).max(10).nullable(),
    note_date: isoDate.nullable(),
  })
  .strict();
export type NoteFieldsRequest = z.infer<typeof NoteFieldsRequest>;

// What the Python service sends back for GET /notes/:id.
export const Note = z.object({
  id: z.number().int(),
  text: z.string(),
  body_part: z.string().nullable(),
  severity: z.number().int().nullable(),
  note_date: z.string().nullable(),
});
export type Note = z.infer<typeof Note>;

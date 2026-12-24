import { z } from "zod";

// Project 4.1: what the journal pages send and what Python sends back.
// Postgres text can't hold the NUL character: reject it here, before Python.
const noNul = (text: string) => !text.includes("\u0000");
// A real calendar date in YYYY-MM-DD: 2026-02-30 and 2026-13-01 are rejected.
const isoDate = z.iso.date();

// What React sends to POST /api/journal. No text = newest first; text = the matching notes, best first.
// The same limits as Python, or stricter: see tests/python-contract.test.ts.
export const JournalRequest = z.object({
  query: z.string().max(1000).refine(noNul, "must not contain NUL").optional(),
  filters: z
    .object({
      body_part: z.string().min(1).max(200).refine(noNul, "must not contain NUL").optional(),
      min_severity: z.number().int().min(1).max(10).optional(),
      date_from: isoDate.optional(),
      date_to: isoDate.optional(),
    })
    .optional(),
});
export type JournalRequest = z.infer<typeof JournalRequest>;

// One note as Python sends it back. score is MiniLM's match score (not 0 to 1), null when no text was typed.
export const JournalNote = z.object({
  id: z.number().int(),
  text: z.string(),
  body_part: z.string().nullable(),
  severity: z.number().int().nullable(),
  note_date: z.string().nullable(),
  score: z.number().nullable(),
});
export type JournalNote = z.infer<typeof JournalNote>;

export const JournalNotes = z.array(JournalNote);
export const BodyParts = z.array(z.string());

// One note on the injury timeline, as Python sends it: IDs and fields only, no note text.
export const TimelinePoint = z.object({
  note_id: z.number().int(),
  note_date: isoDate,
  body_part: z.string(),
  severity: z.number().int().min(1).max(10),
});
export type TimelinePoint = z.infer<typeof TimelinePoint>;
export const Timeline = z.array(TimelinePoint);

// The doctor summary, layer 1, as Python sends it: saved fields only, no note text, no model.
// A value the note or PDF does not say is null: the page shows "not recorded".
const SummaryNote = z.object({
  note_id: z.number().int(),
  note_date: isoDate.nullable(),
  severity: z.number().int().min(1).max(10).nullable(),
  cause: z.string().nullable(),
  side: z.string().nullable(),
});
const SummaryDocument = z.object({
  document_id: z.number().int(),
  doc_date: isoDate.nullable(),
  title: z.string(),
  doc_type: z.string().nullable(),
  doctor: z.string().nullable(),
  clinic: z.string().nullable(),
  diagnosis: z.string().nullable(),
  medications: z.string().nullable(),
  follow_ups: z.string().nullable(),
  side: z.string().nullable(),
});
const PainChange = z.object({
  first_date: isoDate,
  first_severity: z.number().int(),
  latest_date: isoDate,
  latest_severity: z.number().int(),
  trend: z.enum(["lower", "higher", "about_the_same"]),
  text: z.string(),
});
const InjurySummary = z.object({
  body_part: z.string().nullable(),
  first_date: isoDate.nullable(),
  last_date: isoDate.nullable(),
  note_count: z.number().int(),
  highest_severity: z.number().int().nullable(),
  latest_severity: z.number().int().nullable(),
  pain_change: PainChange.nullable(),
  notes: z.array(SummaryNote),
  documents: z.array(SummaryDocument),
});
export const Summary = z.object({ injuries: z.array(InjurySummary) });
export type Summary = z.infer<typeof Summary>;

// What React sends to GET /api/journal/summary, as query parameters. A backwards range is refused here, as in Python.
export const SummaryQuery = z
  .object({ date_from: isoDate.optional(), date_to: isoDate.optional() })
  .refine((q) => !q.date_from || !q.date_to || q.date_from <= q.date_to, "date_from is after date_to");
export type SummaryQuery = z.infer<typeof SummaryQuery>;

// The doctor summary, layer 2: one injury's sentences by topic, quoted from 3 of its notes. Python checks every
// quote word for word before it sends it, so a quote here is always in the note it names.
export const HighlightsRequest = z
  .object({
    body_part: z.string().max(200).refine((v) => !v.includes("\u0000"), "no NUL character").nullable(),
    date_from: isoDate.optional(),
    date_to: isoDate.optional(),
    skip: z.number().int().min(0).max(2000).optional(),
  })
  .strict()
  .refine((q) => !q.date_from || !q.date_to || q.date_from <= q.date_to, "date_from is after date_to");
export type HighlightsRequest = z.infer<typeof HighlightsRequest>;

export const Highlights = z.object({
  status: z.enum(["ok", "none_found", "could_not_check"]),
  highlights: z.array(
    z.object({
      note_id: z.number().int(),
      note_date: isoDate.nullable(),
      category: z.enum(["where", "treatment", "helped", "not_helped", "effect", "limit"]),
      quote: z.string(),
    }),
  ),
  notes_read: z.number().int(),
  notes_in_range: z.number().int(),
  dropped: z.number().int(),
});
export type Highlights = z.infer<typeof Highlights>;

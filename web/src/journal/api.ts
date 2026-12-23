// Project 4.1: the shapes the TS API sends back, and the two calls the Journal page makes.

import { failure } from "../server-message";

export type JournalNote = {
  id: number;
  text: string;
  body_part: string | null;
  severity: number | null;
  note_date: string | null;
  score: number | null; // MiniLM's match score for the text typed (higher = closer); null when nothing was typed
};

export type JournalFilters = {
  body_part?: string;
  min_severity?: number;
  date_from?: string;
  date_to?: string;
};

export async function fetchBodyParts(): Promise<string[]> {
  const response = await fetch("/api/journal/body-parts");
  if (!response.ok) throw await failure(response, "Could not load body parts");
  return response.json();
}

// No text: the newest notes that pass the filters. Text: the notes that match it, best first.
export async function fetchNotes(query: string, filters: JournalFilters): Promise<JournalNote[]> {
  const response = await fetch("/api/journal", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(query ? { query, filters } : { filters }),
  });
  if (!response.ok) throw await failure(response, "Loading the notes failed");
  return response.json();
}

export type SavedNote = { note_id: number; chunks: number; created: boolean }; // created: false = already saved

// Save a new note. Python reads its fields (body part, severity, date) with the language model.
export async function saveNote(text: string): Promise<SavedNote> {
  const response = await fetch("/api/notes", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!response.ok) throw await failure(response, "Saving the note failed");
  return response.json();
}

// All three fields are sent; null means unknown.
export type NoteFields = { body_part: string | null; severity: number | null; note_date: string | null };

export async function fixFields(id: number, fields: NoteFields): Promise<void> {
  const response = await fetch(`/api/notes/${id}/fields`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(fields),
  });
  if (!response.ok) throw await failure(response, "Saving the fixes failed");
}

// One note on the injury timeline: IDs and fields only.
export type TimelinePoint = { note_id: number; note_date: string; body_part: string; severity: number };

export async function fetchTimeline(): Promise<TimelinePoint[]> {
  const response = await fetch("/api/journal/timeline");
  if (!response.ok) throw await failure(response, "Could not load the timeline");
  return response.json();
}

// The doctor summary, layer 1, as the TS API sends it: saved fields only (no note text, no model).
// A value the note or PDF does not say is null: the page shows "not recorded".
export type SummaryNote = {
  note_id: number;
  note_date: string | null;
  severity: number | null;
  cause: string | null;
  side: string | null;
};

export type SummaryDocument = {
  document_id: number;
  doc_date: string | null;
  title: string;
  doc_type: string | null;
  doctor: string | null;
  clinic: string | null;
  diagnosis: string | null;
  medications: string | null;
  follow_ups: string | null;
  side: string | null;
};

export type PainChange = {
  first_date: string;
  first_severity: number;
  latest_date: string;
  latest_severity: number;
  trend: "lower" | "higher" | "about_the_same";
  text: string; // written by code from the numbers
};

export type InjurySummary = {
  body_part: string | null; // null = the notes and PDFs that name no body part
  first_date: string | null;
  last_date: string | null;
  note_count: number;
  highest_severity: number | null;
  latest_severity: number | null;
  pain_change: PainChange | null;
  notes: SummaryNote[];
  documents: SummaryDocument[];
};

export async function fetchSummary(dateFrom: string, dateTo: string): Promise<InjurySummary[]> {
  const params = new URLSearchParams();
  if (dateFrom) params.set("date_from", dateFrom);
  if (dateTo) params.set("date_to", dateTo);
  const response = await fetch(`/api/journal/summary?${params}`);
  if (!response.ok) throw await failure(response, "Loading the summary failed");
  return (await response.json()).injuries;
}

type HighlightCategory = "treatment" | "effect" | "limit";
type Highlight = { note_id: number; note_date: string | null; category: HighlightCategory; quote: string };
export type Highlights = {
  status: "ok" | "none_found" | "could_not_check";
  highlights: Highlight[];
  notes_read: number;
  notes_in_range: number;
  dropped: number;
};

// The injury as the summary names it (null = no body part). Makes one model call: it can take half a minute.
export async function fetchHighlights(bodyPart: string | null, dateFrom: string, dateTo: string): Promise<Highlights> {
  const response = await fetch("/api/journal/summary/highlights", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ body_part: bodyPart, ...(dateFrom && { date_from: dateFrom }), ...(dateTo && { date_to: dateTo }) }),
  });
  if (!response.ok) throw await failure(response, "The highlights could not be made right now. Try again.");
  return response.json();
}

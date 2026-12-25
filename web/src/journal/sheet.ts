// The doctor summary sheet, built from saved facts (code) and the sentences the AI picked. Every line names its source.
import { shortDate } from "../documents/api";
import type { Highlight, InjurySummary, SummaryDocument, SummaryNote } from "./api";
import { sentenceCase } from "./words";

export type Area = InjurySummary & { body_part: string };

// latest: the sentence is from the newest notes of its injury, so it can speak for how things are now.
export type Pick = Highlight & { latest: boolean };

export type Source =
  | { key: string; kind: "note"; noteId: number; date: string | null; quote?: string }
  | { key: string; kind: "pdf"; documentId: number; date: string | null; title: string };

export type Line = { key: string; text: string; sources: Source[] };

export const SECTIONS = [
  ["started", "When it started"],
  ["where", "Where it hurts"],
  ["gone", "How it has gone"],
  ["tried", "What I tried"],
  ["helped", "What helped"],
  ["not_helped", "What did not help"],
  ["tests", "Tests and diagnosis"],
  ["medicines", "Medicines"],
  ["now", "Where I am now"],
] as const;

export type SectionId = (typeof SECTIONS)[number][0];

const TREND_WORDS = { lower: "lower than at first", higher: "higher than at first", about_the_same: "about the same as at first" };

const fromNote = (note: SummaryNote): Source => ({ key: `n${note.note_id}`, kind: "note", noteId: note.note_id, date: note.note_date });

const fromPdf = (document: SummaryDocument): Source => ({
  key: `d${document.document_id}`,
  kind: "pdf",
  documentId: document.document_id,
  date: document.doc_date,
  title: document.title,
});

const ended = (text: string) => (/[.!?]$/.test(text) ? text : `${text}.`);

// Oldest first, the ones without a date last.
const byDate = (a: string | null, b: string | null) => (a === null ? 1 : 0) - (b === null ? 1 : 0) || (a ?? "").localeCompare(b ?? "");

// The last dated pain level, and the note that holds it.
function latestPain(area: Area) {
  const note = area.notes.filter((n) => n.note_date !== null && n.severity !== null).at(-1);
  return note?.note_date && area.latest_severity !== null ? { level: area.latest_severity, date: note.note_date, note } : null;
}

function sides(area: Area): string[] {
  const all = [...area.notes, ...area.documents].flatMap((entry) => entry.side ?? []);
  return [...new Set(all)].sort((a, b) => a.localeCompare(b));
}

const factKey = (area: Area, section: SectionId, key: string) => `${section}-${area.body_part}-${key}`;

// The facts shown above and beside the sheet. A fact whose line the user removed is left out here too.
export function shownFacts(area: Area, removed: string[]) {
  const kept = (section: SectionId, key: string) => !removed.includes(factKey(area, section, key));
  return {
    side: kept("where", "side") ? sides(area).join(" and ") : "",
    first: kept("started", "date") ? area.first_date : null,
    highest: kept("gone", "highest") ? area.highest_severity : null,
    latest: kept("now", "pain") ? latestPain(area) : null,
    trend: kept("gone", "change") && area.pain_change ? TREND_WORDS[area.pain_change.trend] : "",
  };
}

// One short line per area, from saved facts only.
export function glance(area: Area, removed: string[]): string {
  const { side, first, highest, latest, trend } = shownFacts(area, removed);
  const parts = [`${sentenceCase(area.body_part)}${side ? `, ${side} side` : ""}.`];
  if (first) parts.push(`First recorded on ${shortDate(first)}.`);
  if (latest) parts.push(`Pain was last ${latest.level} out of 10${trend ? `, ${trend}` : ""}.`);
  if (highest !== null) parts.push(`The highest was ${highest} out of 10.`);
  return parts.join(" ");
}

// several: the sheet is about more than one area, so each fact says which one it is about.
function factLines(area: Area, several: boolean, lines: Record<SectionId, Line[]>) {
  const say = (text: string) => (several ? `${sentenceCase(area.body_part)}: ${text}` : sentenceCase(text));
  const of = several ? ` (${area.body_part})` : "";
  const add = (section: SectionId, key: string, text: string, sources: Source[]) =>
    lines[section].push({ key: factKey(area, section, key), text, sources });

  if (area.first_date) {
    const note = area.notes.find((n) => n.note_date === area.first_date);
    const pdf = area.documents.find((d) => d.doc_date === area.first_date);
    const source = note ? [fromNote(note)] : pdf ? [fromPdf(pdf)] : [];
    add("started", "date", say(`first recorded on ${shortDate(area.first_date)}.`), source);
  }
  const cause = area.notes.find((n) => n.cause);
  if (cause?.cause) add("started", "cause", say(`the first cause I noted was "${cause.cause}".`), [fromNote(cause)]);

  const entries = [...area.notes.map((n) => ({ side: n.side, source: fromNote(n) })), ...area.documents.map((d) => ({ side: d.side, source: fromPdf(d) }))];
  const found = sides(area);
  if (found.length) {
    const sources = found.flatMap((side) => entries.find((entry) => entry.side === side)?.source ?? []);
    add("where", "side", say(`${found.join(" and ")} side.`), sources);
  }

  const leveled = area.notes.filter((n) => n.note_date !== null && n.severity !== null);
  const change = area.pain_change;
  if (change) {
    const text = say(`pain was ${change.first_severity} out of 10 on ${shortDate(change.first_date)} and ${change.latest_severity} on ${shortDate(change.latest_date)} (${TREND_WORDS[change.trend]}).`);
    add("gone", "change", text, [leveled[0], leveled[leveled.length - 1]].filter(Boolean).map(fromNote));
  }
  const highest = area.notes.find((n) => n.severity === area.highest_severity);
  if (area.highest_severity !== null && highest)
    add("gone", "highest", say(`the highest pain I recorded was ${area.highest_severity} out of 10.`), [fromNote(highest)]);

  const latest = latestPain(area);
  if (latest) add("now", "pain", say(`pain was last ${latest.level} out of 10, on ${shortDate(latest.date)}.`), [fromNote(latest.note)]);

  // What the PDFs say, newest first: the same words twice are one line.
  const documents = [...area.documents].sort((a, b) => (b.doc_date ?? "").localeCompare(a.doc_date ?? ""));
  const fields = [
    ["tests", "diagnosis", "Diagnosis"],
    ["tests", "follow_ups", "Follow-up"],
    ["medicines", "medications", "Medicines"],
  ] as const;
  for (const [section, field, label] of fields) {
    const seen = new Set<string>();
    for (const document of documents) {
      const value = document[field]?.trim();
      if (!value || seen.has(value.toLowerCase())) continue;
      seen.add(value.toLowerCase());
      add(section, `${field}-${document.document_id}`, `${label}${of}: ${ended(value)}`, [fromPdf(document)]);
    }
  }
}

export function buildSheet(areas: Area[], picks: Pick[]): Record<SectionId, Line[]> {
  const lines = Object.fromEntries(SECTIONS.map(([id]) => [id, [] as Line[]])) as Record<SectionId, Line[]>;
  for (const area of areas) factLines(area, areas.length > 1, lines);
  for (const pick of [...picks].sort((a, b) => byDate(a.note_date, b.note_date))) {
    // A limit from an older note may be over by now, so only the newest notes say where things stand.
    const section: SectionId = { where: "where", treatment: "tried", helped: "helped", not_helped: "not_helped", effect: "gone", limit: pick.latest ? "now" : "gone" }[
      pick.category
    ] as SectionId;
    const date = pick.category === "limit" && pick.note_date ? `${shortDate(pick.note_date)}: ` : "";
    lines[section].push({
      key: `q-${pick.note_id}-${pick.quote}`,
      text: `${date}${ended(pick.quote)}`,
      sources: [{ key: `n${pick.note_id}:${pick.quote}`, kind: "note", noteId: pick.note_id, date: pick.note_date, quote: pick.quote }],
    });
  }
  return lines;
}

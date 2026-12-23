// One full note from the TS API, to show a citation in context.

import { failure } from "../server-message";

export type Note = {
  id: number;
  text: string;
  body_part: string | null;
  severity: number | null;
  note_date: string | null;
};

export async function fetchNote(id: number): Promise<Note> {
  const response = await fetch(`/api/notes/${id}`);
  if (!response.ok) throw await failure(response, "Could not load the note");
  return response.json();
}

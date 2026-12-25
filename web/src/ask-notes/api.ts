// One full note from the TS API, to show a citation in context.

import { callApi } from "../call-api";
import { failure } from "../server-message";

export type Note = {
  id: number;
  text: string;
  body_part: string | null;
  severity: number | null;
  note_date: string | null;
};

// No such note: it may have been deleted since the answer that quotes it.
export class NoteNotFound extends Error {}

export async function fetchNote(id: number): Promise<Note> {
  const response = await callApi(`/api/notes/${id}`);
  if (response.status === 404) throw new NoteNotFound("Note not found");
  if (!response.ok) throw await failure(response, "Could not load the note");
  return response.json();
}

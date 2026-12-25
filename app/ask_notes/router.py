from datetime import date

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, field_validator

from app.ask_notes.ingest import (
    IngestResult,
    Note,
    NoteFields,
    delete_note,
    fix_fields,
    get_note,
    ingest_note,
)
from app.core.auth_router import CurrentUser
from app.core.env import require_env
from app.core.request_limits import StrictRequest

# One note: save it, read it, correct the fields the model extracted, delete it. app/api.py plugs this router into the one
# FastAPI app. Questions go through the agent, whose askNotes tool runs ask().
router = APIRouter(tags=["ask notes"])


def reject_nul(text: str) -> str:
    """Postgres text can't store the NUL character: reject it with a 422 here, not a 500 later."""
    if "\x00" in text:
        raise ValueError("must not contain the NUL character")
    return text


class NoteRequest(StrictRequest):
    text: str = Field(min_length=1, max_length=20_000, pattern=r"\S")  # at least one non-space character

    @field_validator("text")
    @classmethod
    def no_nul_character(cls, text: str) -> str:
        return reject_nul(text)


class NoteFieldsRequest(StrictRequest):
    """The corrected fields. All three are required (a missing one would clear it); null means unknown."""

    body_part: str | None = Field(max_length=100)
    severity: int | None = Field(ge=1, le=10)
    note_date: date | None

    @field_validator("body_part")
    @classmethod
    def clean_body_part(cls, body_part: str | None) -> str | None:
        if body_part is None:
            return None
        reject_nul(body_part)
        return body_part.strip() or None  # only spaces = unknown


@router.post("/notes")
def save_note_endpoint(request: NoteRequest, user: CurrentUser) -> IngestResult:
    """Save a note: extract its fields, chunk it, embed the chunks. Saving it again changes nothing."""
    return ingest_note(request.text, require_env("EMBED_MODEL"), user.id)


@router.get("/notes/{note_id}")
def get_note_endpoint(note_id: int, user: CurrentUser) -> Note:
    """One full note, so the page can show a citation in context and highlight the quote."""
    note = get_note(note_id, user.id)
    if note is None:
        raise HTTPException(status_code=404, detail="Note not found.")
    return note


@router.put("/notes/{note_id}/fields")
def fix_fields_endpoint(note_id: int, request: NoteFieldsRequest, user: CurrentUser) -> Note:
    """Correct a note's extracted fields (New entry: confirm or fix after saving). 404 if it isn't yours."""
    note = fix_fields(note_id, NoteFields(**request.model_dump()), user.id)
    if note is None:
        raise HTTPException(status_code=404, detail="Note not found.")
    return note


@router.delete("/notes/{note_id}", status_code=204)
def delete_note_endpoint(note_id: int, request: Request, user: CurrentUser) -> None:
    """Delete a note for good. 404 if it isn't yours."""
    if not delete_note(note_id, user.id):
        raise HTTPException(status_code=404, detail="Note not found.")
    request.app.state.forget_chats(user.id)

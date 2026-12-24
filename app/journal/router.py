"""Project 4.1: the journal pages' endpoints. app/api.py plugs this router into the one FastAPI app.

POST /journal              this user's notes, filtered exactly; optional text finds the matching ones
GET  /journal/body-parts   the body parts in this user's notes, for the dropdown
GET  /journal/timeline     severity over time per body part, from the saved fields (no note text)
GET  /journal/summary      the doctor summary, layer 1: each injury's notes and PDFs, by plain code (no note text, no model)
POST /journal/summary/highlights  layer 2: sentences by topic for one injury, quoted from 3 of its notes (one model call, checked)

They replace Project 1's /search and /body-parts, which read the old JSON file, not the Postgres notes
the agent uses. Note text goes to the user's own page only, never to the logs.
"""

from datetime import date

from fastapi import APIRouter, HTTPException
from pydantic import Field, field_validator, model_validator

from app.ask_notes.router import reject_nul
from app.core.auth_router import CurrentUser
from app.core.env import require_env
from app.core.request_limits import StrictRequest
from app.journal.notes import (
    JournalNote,
    TimelinePoint,
    body_parts,
    journal_notes,
    timeline,
)
from app.journal.highlights import Highlights, highlights
from app.journal.summary import MAX_NOTES, Summary, summary
from app.core.search_filters import SearchFilters

router = APIRouter(tags=["journal"])


class HighlightsRequest(StrictRequest):
    body_part: str | None = Field(max_length=200)  # the injury as the summary shows it; null = the group with no body part
    date_from: date | None = None
    date_to: date | None = None
    skip: int = Field(default=0, ge=0, le=MAX_NOTES)  # how many of the newest notes were already read

    @field_validator("body_part")
    @classmethod
    def no_nul(cls, body_part: str | None) -> str | None:
        if body_part is not None:
            reject_nul(body_part)
        return body_part

    @model_validator(mode="after")
    def range_is_forwards(self) -> "HighlightsRequest":
        if self.date_from is not None and self.date_to is not None and self.date_from > self.date_to:
            raise ValueError("date_from is after date_to.")
        return self


class JournalRequest(StrictRequest):
    query: str | None = Field(default=None, max_length=1_000)  # empty or only spaces = no text
    filters: SearchFilters | None = None

    @field_validator("query")
    @classmethod
    def blank_is_none(cls, query: str | None) -> str | None:
        if query is None:
            return None
        reject_nul(query)
        return query.strip() or None

    @field_validator("filters")
    @classmethod
    def no_nul_in_body_part(cls, filters: SearchFilters | None) -> SearchFilters | None:
        if filters is not None and filters.body_part is not None:
            reject_nul(filters.body_part)
        return filters


@router.post("/journal")
def journal_endpoint(request: JournalRequest, user: CurrentUser) -> list[JournalNote]:
    """Newest first without text; with text, the matching notes, best first (best_search, no chat model)."""
    embed_model = require_env("EMBED_MODEL") if request.query else None
    return journal_notes(user.id, request.filters, request.query, embed_model)


@router.get("/journal/body-parts")
def body_parts_endpoint(user: CurrentUser) -> list[str]:
    return body_parts(user.id)


@router.get("/journal/timeline")
def timeline_endpoint(user: CurrentUser) -> list[TimelinePoint]:
    return timeline(user.id)


@router.get("/journal/summary")
def summary_endpoint(user: CurrentUser, date_from: date | None = None, date_to: date | None = None) -> Summary:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from is after date_to.")
    return summary(user.id, date_from=date_from, date_to=date_to)


@router.post("/journal/summary/highlights")
def highlights_endpoint(request: HighlightsRequest, user: CurrentUser) -> Highlights:
    return highlights(user.id, body_part=request.body_part, date_from=request.date_from, date_to=request.date_to,
                      skip=request.skip)

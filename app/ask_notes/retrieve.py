"""Find the chunks closest in meaning to a question, with the same field filters as Project 1."""

import re
from datetime import date

from pydantic import BaseModel, Field, model_validator

from app.core.db import connect
from app.core.embed import embed_query
from app.semantic_search.search import SearchFilters


class DocumentFilters(SearchFilters):
    """The filters of a note search, plus the exact-path filters that narrow PDF chunks only: a note has no doctor, and a note's
    date is not filtered by a date the question names. Project 1's SearchFilters and the API's filter body stay as they are."""

    doctor: str | None = Field(default=None, max_length=100)
    doc_date_from: date | None = None
    doc_date_to: date | None = None


class RetrievedChunk(BaseModel):
    """A chunk of a note (note_id, with offsets) or of a PDF (document_id, with page and section): exactly one of the two."""

    chunk_id: int
    note_id: int | None = None
    document_id: int | None = None
    position: int
    start: int | None = None  # where the chunk sits in the note's text, for highlighting the citation; None for a PDF chunk
    end: int | None = None
    text: str
    score: float  # cosine similarity: 1 = same meaning, 0 = unrelated
    body_part: str | None
    severity: int | None
    note_date: date | None  # the note's date, or the document's doc_date for a PDF chunk
    page: int | None = None  # PDF chunks only
    section_title: str | None = None
    title: str | None = None  # the document's title (the name it was uploaded with)

    @model_validator(mode="after")
    def one_owner(self) -> "RetrievedChunk":
        if (self.note_id is None) == (self.document_id is None):
            raise ValueError("a chunk belongs to a note or to a document: exactly one of note_id and document_id")
        return self


def like_pattern(text: str) -> str:
    """'knee' -> '%knee%', with % and _ escaped so they match themselves, not anything."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def doctor_pattern(last_name: str) -> str:
    """'Hall' -> a whole-word, any-case regex: it finds 'Dr. Nora Hall' but not 'Dr. Ines Marshall'."""
    return rf"\m{re.escape(last_name)}\M"


# The first part (eligible) keeps only this user's chunks that pass the filters. MATERIALIZED makes Postgres
# finish that part first, so the last SELECT ranks every eligible chunk exactly. Without it, Postgres can use the
# HNSW index, which looks at only ~40 nearest chunks and filters afterwards: if those belong to other users
# or fail the filters, you get fewer than top_k results, or none.
# The first arm is the user's notes. The second is the user's PDFs (documents.user_id), and it is off unless %(documents)s is
# true, so a caller that expects notes never meets a PDF chunk. A PDF has no severity, so min_severity leaves PDFs out.
SQL = """
WITH eligible AS MATERIALIZED (
    SELECT c.id, c.note_id, NULL::bigint AS document_id, c.position, c.start_offset, c.end_offset, c.text, c.embedding,
           n.body_part, n.severity, n.note_date, NULL::int AS page, NULL::text AS section_title, NULL::text AS title
    FROM chunks c
    JOIN notes n ON n.id = c.note_id
    WHERE n.user_id = %(user_id)s
      AND c.embed_model = %(embed_model)s
      AND (%(body_part)s::text IS NULL OR n.body_part ILIKE %(body_part)s)
      AND (%(min_severity)s::int IS NULL OR n.severity >= %(min_severity)s)
      AND (%(date_from)s::date IS NULL OR n.note_date >= %(date_from)s)
      AND (%(date_to)s::date IS NULL OR n.note_date <= %(date_to)s)
    UNION ALL
    SELECT c.id, NULL::bigint, c.document_id, c.position, NULL::int, NULL::int, c.text, c.embedding,
           d.body_part, NULL::int, d.doc_date, c.page, c.section_title, d.original_name
    FROM chunks c
    JOIN documents d ON d.id = c.document_id
    WHERE %(documents)s
      AND d.user_id = %(user_id)s
      AND c.embed_model = %(embed_model)s
      AND (%(body_part)s::text IS NULL OR d.body_part ILIKE %(body_part)s)
      AND %(min_severity)s::int IS NULL
      AND (%(date_from)s::date IS NULL OR d.doc_date >= %(date_from)s)
      AND (%(date_to)s::date IS NULL OR d.doc_date <= %(date_to)s)
      AND (%(doctor)s::text IS NULL OR d.doctor ~* %(doctor)s)
      AND (%(doc_date_from)s::date IS NULL OR d.doc_date >= %(doc_date_from)s)
      AND (%(doc_date_to)s::date IS NULL OR d.doc_date <= %(doc_date_to)s)
)
SELECT id, note_id, document_id, position, start_offset, end_offset, text,
       1 - (embedding <=> %(question)s::vector) AS score,
       body_part, severity, note_date, page, section_title, title
FROM eligible
ORDER BY embedding <=> %(question)s::vector
LIMIT %(top_k)s
"""


def filter_params(filters: SearchFilters | None, user_id: str, embed_model: str, documents: bool) -> dict[str, object]:
    """The query parameters both searches share: the note filters, and the exact-path filters that only PDF chunks see."""
    filters = filters or SearchFilters()
    exact = filters if isinstance(filters, DocumentFilters) else DocumentFilters.model_validate(filters.model_dump())
    return {
        "user_id": user_id,
        "embed_model": embed_model,
        "documents": documents,
        "body_part": like_pattern(filters.body_part) if filters.body_part else None,
        "min_severity": filters.min_severity,
        "date_from": filters.date_from,
        "date_to": filters.date_to,
        "doctor": doctor_pattern(exact.doctor) if exact.doctor else None,
        "doc_date_from": exact.doc_date_from,
        "doc_date_to": exact.doc_date_to,
    }


def retrieve(
    question: str,
    embed_model: str,
    filters: SearchFilters | None = None,
    top_k: int = 5,
    *,
    user_id: str,
    documents: bool = False,
) -> list[RetrievedChunk]:
    """Question in, the top_k closest chunks out, best first. Filters are applied inside the same SQL query.

    Notes only, unless `documents` is true: then the user's PDF chunks are searched with them."""
    if top_k < 1:
        raise ValueError(f"top_k must be 1 or more, got {top_k}")
    question_vector = embed_query(question, embed_model)
    params = {**filter_params(filters, user_id, embed_model, documents), "question": str(question_vector), "top_k": top_k}
    with connect(read_limits=True) as conn:  # a locked or slow table fails in seconds, never hangs
        rows = conn.execute(SQL, params).fetchall()
    return [
        RetrievedChunk(
            chunk_id=row[0], note_id=row[1], document_id=row[2], position=row[3], start=row[4], end=row[5], text=row[6],
            score=float(row[7]), body_part=row[8], severity=row[9], note_date=row[10],
            page=row[11], section_title=row[12], title=row[13],
        )
        for row in rows
    ]

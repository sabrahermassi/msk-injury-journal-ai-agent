"""Project 4.1: the Journal tab. This user's notes from Postgres, filtered exactly by their saved fields.

No chat model: the filters are plain SQL, so "knee, severity 6+, in March" returns exactly those notes.
Without text, the newest notes come first. With text, the notes come from the same search the agent
uses (best_search: BM25 + vector, then the MiniLM cross-encoder), with the same filters. Each note
scores by its best chunk, and notes MiniLM scores below MIN_MATCH are dropped. Text that shares no word
with any note and that MiniLM finds nothing close to ("zzqx") lists nothing.

The timeline is the same saved fields over time: severity by date, per body part. Plain SQL again.
"""

from datetime import date

from pydantic import BaseModel

from app.ask_notes.best_search import best_search
from app.ask_notes.ingest import Note
from app.ask_notes.retrieve import RetrievedChunk, like_pattern
from app.core.db import connect
from app.rag_evals.bm25 import BM25Retriever
from app.semantic_search.search import SearchFilters

MAX_NOTES = 50  # one page of the Journal

# MiniLM's score for "this note is about the text typed" (not a cosine: about -12 unrelated to +10 a
# close match). Notes below it are hidden. Set from the golden set with the threshold sweep
# (python -m app.rag_evals.threshold --mode weighted-0.7+minilm --thresholds ...): -11.5 is the highest
# value that keeps recall@5 at 98%, the same as no cutoff; -11 already drops it to 96%, -5 to 83%.
# Missing a real note is worse than an extra one, so it only hides the clearly unrelated.
MIN_MATCH = -11.5

# MIN_MATCH alone can't hide nonsense: "zzqx" scores about -11.3 against every note, as high as some
# real matches. So each search is also checked as a whole: when no note shares a word with the text
# (BM25 finds nothing) and even the best note scores under CLEAR_MATCH, nothing is related: no notes.
# Real text nearly always shares a word with some note; when it doesn't (other words for the same
# thing), MiniLM scores the right note well above -9.
CLEAR_MATCH = -9.0

# The same filters as retrieve() (askNotes): body part as "contains", the rest exact. A note without a
# date never matches a date filter.
WHERE = """
    n.user_id = %(user_id)s
    AND (%(body_part)s::text IS NULL OR n.body_part ILIKE %(body_part)s)
    AND (%(min_severity)s::int IS NULL OR n.severity >= %(min_severity)s)
    AND (%(date_from)s::date IS NULL OR n.note_date >= %(date_from)s)
    AND (%(date_to)s::date IS NULL OR n.note_date <= %(date_to)s)
"""

NEWEST_FIRST = f"""
SELECT n.id, n.text, n.body_part, n.severity, n.note_date, NULL::float AS score
FROM notes n
WHERE {WHERE}
ORDER BY n.note_date DESC NULLS LAST, n.id DESC
LIMIT %(limit)s
"""

# The notes best_search found, by id. The filters were applied by the search; user_id is checked again.
BY_ID = """
SELECT n.id, n.text, n.body_part, n.severity, n.note_date
FROM notes n
WHERE n.user_id = %(user_id)s AND n.id = ANY(%(ids)s)
"""

BODY_PARTS = """
SELECT DISTINCT lower(body_part) FROM notes
WHERE user_id = %s AND body_part IS NOT NULL AND body_part <> ''
ORDER BY 1
"""

MAX_POINTS = 1_000  # the timeline's cap: years of daily notes

# Only notes with all three fields can go on the chart. Body parts in lower case, like the dropdown.
# Over the cap, the newest notes are kept: pick them newest first, then put them back in date order.
TIMELINE = """
SELECT id, note_date, body_part, severity FROM (
    SELECT id, note_date, lower(body_part) AS body_part, severity FROM notes
    WHERE user_id = %s AND note_date IS NOT NULL AND severity IS NOT NULL
      AND body_part IS NOT NULL AND body_part <> ''
    ORDER BY note_date DESC, id DESC
    LIMIT %s
) newest
ORDER BY note_date, id
"""


class JournalNote(Note):
    score: float | None  # MiniLM's match score for the text typed (higher = closer); None when nothing was typed


def best_per_note(chunks: list[RetrievedChunk], min_score: float = MIN_MATCH) -> dict[int, float]:
    """Note id -> its best chunk's score, best note first. Notes whose best chunk is under min_score go."""
    best: dict[int, float] = {}
    for chunk in chunks:
        if chunk.note_id is None:  # a PDF chunk: the journal lists notes only
            continue
        if chunk.score >= min_score and chunk.score > best.get(chunk.note_id, float("-inf")):
            best[chunk.note_id] = chunk.score
    return dict(sorted(best.items(), key=lambda item: -item[1]))  # stable: ties keep the search order


def journal_notes(
    user_id: str,
    filters: SearchFilters | None = None,
    query: str | None = None,
    embed_model: str | None = None,
    limit: int = MAX_NOTES,
) -> list[JournalNote]:
    """This user's notes that pass every filter set: newest first, or best match first when there is text."""
    filters = filters or SearchFilters()
    if query:
        if embed_model is None:
            raise ValueError("ranking by meaning needs an embed_model")
        return matching_notes(query, filters, embed_model, user_id, limit)
    params: dict[str, object] = {
        "user_id": user_id,
        "body_part": like_pattern(filters.body_part) if filters.body_part else None,
        "min_severity": filters.min_severity,
        "date_from": filters.date_from,
        "date_to": filters.date_to,
        "limit": limit,
    }
    with connect(read_limits=True) as conn:  # a locked or slow table fails in seconds, never hangs
        rows = conn.execute(NEWEST_FIRST, params).fetchall()
    return [
        JournalNote(id=r[0], text=r[1], body_part=r[2], severity=r[3], note_date=r[4], score=None)
        for r in rows
    ]


def matching_notes(
    query: str, filters: SearchFilters, embed_model: str, user_id: str, limit: int
) -> list[JournalNote]:
    """The notes the best search finds for the text, best first, without the ones MiniLM calls unrelated.
    MiniLM scores `limit` chunks, so a note can only show if one of its chunks is among them."""
    scores = best_per_note(best_search(query, embed_model, filters, limit, user_id, documents=False))
    if not scores:
        return []
    if max(scores.values()) < CLEAR_MATCH and not shares_a_word(query, filters, embed_model, user_id):
        return []  # nonsense: nothing matches, so nothing shows
    with connect(read_limits=True) as conn:
        rows = conn.execute(BY_ID, {"user_id": user_id, "ids": list(scores)}).fetchall()
    by_id = {r[0]: r for r in rows}
    return [
        JournalNote(id=r[0], text=r[1], body_part=r[2], severity=r[3], note_date=r[4], score=score)
        for note_id, score in scores.items()
        if (r := by_id.get(note_id)) is not None
    ][:limit]


def shares_a_word(query: str, filters: SearchFilters, embed_model: str, user_id: str) -> bool:
    """Whether any note passing the filters has a word of the text (BM25, stop words ignored)."""
    return bool(BM25Retriever(embed_model, user_id).search(query, 1, filters))


def body_parts(user_id: str) -> list[str]:
    """Every body part in this user's notes, lower case, once each: the Journal's dropdown."""
    with connect(read_limits=True) as conn:
        return [row[0] for row in conn.execute(BODY_PARTS, (user_id,)).fetchall()]


class TimelinePoint(BaseModel):
    """One note on the injury timeline. IDs and fields only: no note text."""
    note_id: int
    note_date: date
    body_part: str
    severity: int


def timeline(user_id: str, limit: int = MAX_POINTS) -> list[TimelinePoint]:
    """Severity over time, oldest first, for every note with a date, a severity and a body part.
    Over the limit, the newest notes are the ones kept."""
    with connect(read_limits=True) as conn:
        rows = conn.execute(TIMELINE, (user_id, limit)).fetchall()
    return [TimelinePoint(note_id=r[0], note_date=r[1], body_part=r[2], severity=r[3]) for r in rows]

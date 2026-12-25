"""BM25 keyword search over the same chunks Project 2 searches by meaning.

Postgres turns text into "lexemes": lowercase word stems without stop words
("I sprained my ankles" -> sprain, ankl). BM25 itself is written here in plain Python, so you can read
the formula instead of trusting a library.

BM25 score of a chunk for a question = sum over the question's words that appear in the chunk of
    idf(word) * tf * (k1 + 1) / (tf + k1 * (1 - b + b * chunk_length / average_length))
- tf: how often the word is in this chunk. More is better, with diminishing returns (k1).
- idf: rare words count more. A word in every chunk ("pain") is worth little; "scaphoid" is worth a lot.
- b: long chunks are penalised a little, since they contain more words by chance.
"""

import math
from dataclasses import dataclass, field
from datetime import date

from app.ask_notes.retrieve import RetrievedChunk, filter_params
from app.core.db import connect
from app.core.search_filters import SearchFilters

K1 = 1.2  # how fast repeated words stop adding score (the usual default)
B = 0.75  # how much long chunks are penalised (the usual default)

# unnest(tsvector) gives one row per (lexeme, positions); the number of positions is the count (tf). The second arm is the PDFs,
# off unless %(documents)s, as in retrieve.SQL. A PDF's section title counts as its words: "Plan" is often only there.
CHUNK_TERMS = """
WITH eligible AS (
    SELECT c.id, c.note_id, NULL::bigint AS document_id, c.position, c.start_offset, c.end_offset, c.text,
           n.body_part, n.severity, n.note_date, NULL::int AS page, NULL::text AS section_title, NULL::text AS title,
           NULL::text AS doctor
    FROM chunks c
    JOIN notes n ON n.id = c.note_id
    WHERE n.user_id = %(user_id)s
      AND c.embed_model = %(embed_model)s
      AND (%(body_part)s::text IS NULL OR n.body_part ILIKE %(body_part)s)
      AND (%(min_severity)s::int IS NULL OR n.severity >= %(min_severity)s)
      AND (%(date_from)s::date IS NULL OR n.note_date >= %(date_from)s)
      AND (%(date_to)s::date IS NULL OR n.note_date <= %(date_to)s)
    UNION ALL
    SELECT c.id, NULL::bigint, c.document_id, c.position, NULL::int, NULL::int, c.text,
           d.body_part, NULL::int, d.doc_date, c.page, c.section_title, d.original_name, d.doctor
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
SELECT e.id, e.note_id, e.document_id, e.position, e.start_offset, e.end_offset, e.text,
       e.body_part, e.severity, e.note_date, e.page, e.section_title, e.title, e.doctor,
       t.lexeme, cardinality(t.positions)
FROM eligible e
CROSS JOIN LATERAL unnest(to_tsvector('english', concat_ws(' ', e.section_title, e.text))) AS t
"""

QUESTION_TERMS = "SELECT lexeme FROM unnest(to_tsvector('english', %s))"


@dataclass
class Doc:
    """One chunk as BM25 sees it: its fields, and how often each lexeme appears in it."""

    chunk_id: int
    note_id: int | None
    position: int
    start: int | None
    end: int | None
    text: str
    body_part: str | None
    severity: int | None
    note_date: date | None  # the note's date, or the document's date for a PDF chunk
    document_id: int | None = None  # a PDF chunk has document_id, page and section_title in place of note_id and the offsets
    page: int | None = None
    section_title: str | None = None
    title: str | None = None
    doctor: str | None = None
    terms: dict[str, int] = field(default_factory=dict)

    @property
    def length(self) -> int:
        return sum(self.terms.values())


def bm25_scores(question_terms: list[str], docs: list[Doc], k1: float = K1, b: float = B) -> list[float]:
    """The BM25 score of every doc for the question (0 when they share no word). Pure function."""
    if not docs:
        return []
    n_docs = len(docs)
    average_length = sum(d.length for d in docs) / n_docs or 1.0
    docs_with = {term: sum(1 for d in docs if term in d.terms) for term in set(question_terms)}
    scores = []
    for doc in docs:
        score = 0.0
        for term in set(question_terms):
            tf = doc.terms.get(term, 0)
            if tf == 0:
                continue
            n = docs_with[term]
            idf = math.log(1 + (n_docs - n + 0.5) / (n + 0.5))
            score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * doc.length / average_length))
        scores.append(score)
    return scores


class BM25Retriever:
    """Keyword search: strong on exact words (names, numbers, rare terms), blind to synonyms."""

    name = "bm25"

    def __init__(self, embed_model: str, user_id: str, documents: bool = False) -> None:
        self.embed_model = embed_model  # chunks are stored once per embedding model; pick one set
        self.user_id = user_id
        self.documents = documents  # also search the user's PDF chunks (off: notes only)

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        params = filter_params(filters, self.user_id, self.embed_model, self.documents)
        with connect(with_vectors=False, read_limits=True) as conn:
            question_terms = [row[0] for row in conn.execute(QUESTION_TERMS, (question,)).fetchall()]
            rows = conn.execute(CHUNK_TERMS, params).fetchall()

        docs: dict[int, Doc] = {}
        for row in rows:
            doc = docs.get(row[0])
            if doc is None:
                doc = docs[row[0]] = Doc(
                    chunk_id=row[0], note_id=row[1], document_id=row[2], position=row[3], start=row[4], end=row[5], text=row[6],
                    body_part=row[7], severity=row[8], note_date=row[9], page=row[10], section_title=row[11], title=row[12],
                    doctor=row[13],
                )
            doc.terms[row[14]] = row[15]
        ranked = sorted(zip(bm25_scores(question_terms, list(docs.values())), docs.values()), key=lambda p: -p[0])
        return [
            RetrievedChunk(
                chunk_id=d.chunk_id, note_id=d.note_id, document_id=d.document_id, position=d.position, start=d.start, end=d.end,
                text=d.text, score=score, body_part=d.body_part, severity=d.severity, note_date=d.note_date,
                page=d.page, section_title=d.section_title, title=d.title, doctor=d.doctor,
            )
            for score, d in ranked[:top_k]
            if score > 0  # no shared word: not a keyword match at all
        ]

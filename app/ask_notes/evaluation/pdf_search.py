"""Does the best search (BM25 + vector, then MiniLM) find the right PDF chunk, and does the exact path help?

The 15 readable fake PDFs are saved in the test database as one synthetic user: each PDF as a document row (its 8 fields from
the hand-written answers in eval/redesign/documents/fields.json), its chunks cut at the chosen size, each embedded with the
chosen header in front (the header is not saved in the chunk's text). Then the 16 questions that have an answer
(eval/redesign/documents/questions.json) go through five ways of searching:

- vector: meaning only.
- bm25: words only.
- weighted 0.7: both fused (0.7 vector, 0.3 BM25).
- best search: the fused result read again by MiniLM, the search the app answers from.
- best search + exact path: the same, after a named doctor or date has narrowed the PDFs by SQL (exact_path.py).

A chunk is relevant when it comes from the expected document and holds an expected quote (spaces ignored), as in the chunk-size
and prefix tests. Winner, fixed before the run: most questions with a relevant chunk in the top 5, then the higher MRR@5, then
fewer characters shown; a tie keeps the first way in the list, so a more complex search must earn its place.

`ingest()` is not built yet, so the loader here is only for this evaluation. It needs a database whose name ends in `_eval`
and touches only the synthetic user below, whose rows it deletes before and after. It never reads real notes.

Run once with real models: uv run --env-file .env.eval python -m app.ask_notes.evaluation.pdf_search
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from functools import partial

from app.ask_notes.evaluation.chunk_size import answerable_questions, caching, score
from app.ask_notes.evaluation.pdf_prefix import load_fields
from app.ask_notes.evaluation.table_chunks import DOCUMENTS, RESULTS, TOP, DocumentQuestion, readable_documents
from app.ask_notes.exact_path import with_exact_filters
from app.ask_notes.pdf_check import check_pdf
from app.ask_notes.pdf_chunker import MAX_CHARS, OVERLAP, PdfChunk, chunk_pdf
from app.ask_notes.pdf_fields import DocumentFields
from app.ask_notes.pdf_prefix import texts_to_embed
from app.ask_notes.retrieve import RetrievedChunk
from app.core.database_guard import require_eval_database
from app.core.db import connect
from app.core.embed import embed_documents
from app.rag_evals.metrics import summarize
from app.rag_evals.retriever import Retriever
from app.rag_evals.retrievers import make_retriever
from app.semantic_search.search import SearchFilters

MODEL = "nomic-embed-text"
USER = "eval-pdf-search"  # a synthetic user: its documents are deleted before and after the run
DEPTH = 20  # chunks asked of every search, so the place of a question's first relevant chunk is known down to 20


@dataclass(frozen=True)
class Method:
    label: str
    mode: str  # a mode name of rag_evals.retrievers.make_retriever
    exact: bool = False  # narrow the PDFs by a named doctor or date first


METHODS = (
    Method("vector", "vector"),
    Method("bm25", "bm25"),
    Method("weighted 0.7 (BM25 + vector)", "weighted-0.7"),
    Method("best search (+ MiniLM)", "weighted-0.7+minilm"),
    Method("best search + exact path", "weighted-0.7+minilm", exact=True),
)


@dataclass(frozen=True)
class Row:
    method: str
    hit: float  # hit@5: the share of questions with a relevant chunk in the top 5
    recall: float
    mrr: float
    chars_shown: float  # characters of the top 5, averaged over the questions
    ranks: dict[str, int | None]  # per question: place of the first relevant chunk, None if not in the first DEPTH


def parse_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def delete_documents(user_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM documents WHERE user_id = %s", (user_id,))  # its chunks go with them


def save_document(user_id: str, name: str, data: bytes, fields: DocumentFields, chunks: list[PdfChunk], vectors: list[list[float]], pages: int) -> int:
    """One PDF as a document row and its chunks. The chunk text is the PDF's own text: the header is only in the vector."""
    with connect() as conn:
        row = conn.execute(
            "INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count, doc_date, doctor, clinic, diagnosis,"
            " medications, follow_ups, body_part, doc_type) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (user_id, hashlib.sha256(data).hexdigest(), "data/docs/not-saved", name, pages, parse_date(fields.doc_date), fields.doctor,
             fields.clinic, fields.diagnosis, fields.medications, fields.follow_ups, fields.body_part, fields.doc_type),
        ).fetchone()
        assert row is not None
        for chunk, vector in zip(chunks, vectors, strict=True):
            conn.execute(
                "INSERT INTO chunks (document_id, position, page, section_title, text, embedding, embed_model)"
                " VALUES (%s, %s, %s, %s, %s, %s::vector, %s)",
                (row[0], chunk.position, chunk.page, chunk.section_title, chunk.text, str(vector), MODEL),
            )
    return int(row[0])


def load_documents(user_id: str, embed: Callable[[list[str]], list[list[float]]], only: list[str] | None = None) -> dict[str, int]:
    """Save the readable fake PDFs as documents of the user. Returns the number of chunks per PDF name."""
    fields = load_fields()
    counts = {}
    for name, data in readable_documents().items():
        if only is not None and name not in only:
            continue
        text = check_pdf(data)
        chunks = chunk_pdf(text.layout, max_chars=MAX_CHARS, overlap=OVERLAP)
        vectors = embed(texts_to_embed(fields[name], chunks))
        save_document(user_id, name, data, fields[name], chunks, vectors, len(text.pages))
        counts[name] = len(chunks)
    return counts


def as_ranking(chunks: list[RetrievedChunk]) -> list[tuple[str, PdfChunk]]:
    """What a search found, as the pairs the shared scoring reads: the document's name and the chunk's own text."""
    return [(c.title or "", PdfChunk(c.position, c.page or 0, c.section_title, "text", c.text)) for c in chunks]


def measure(method: Method, questions: list[DocumentQuestion], retriever: Retriever, user_id: str = USER) -> Row:
    cases, shown, ranks = [], [], {}
    for question in questions:
        filters: SearchFilters | None = with_exact_filters(question.question, None, user_id, MODEL) if method.exact else None
        case, first, characters = score(question, as_ranking(retriever.search(question.question, DEPTH, filters)))
        cases.append(case)
        shown.append(characters)
        ranks[question.id] = first
    summary = summarize(cases)
    return Row(method.label, summary.hit_rate, summary.recall, summary.mrr, sum(shown) / len(shown), ranks)


def ranking_key(row: Row) -> tuple[float, float, float]:
    """Smaller is better: more hits, then a higher MRR, then fewer characters shown."""
    return (-round(row.hit, 6), -round(row.mrr, 6), round(row.chars_shown, 6))


def winner(rows: list[Row]) -> Row:
    """The best row. On a tie the first one in the list wins."""
    return min(rows, key=ranking_key)


def print_table(rows: list[Row], total: int) -> None:
    print(f"{'Search':<32} {'Hit@5':>7} {'Recall':>6} {'MRR@5':>6} {'Shown':>6}")
    for row in rows:
        print(f"{row.method:<32} {round(row.hit * total):>3}/{total:<3} {row.recall:>6.2f} {row.mrr:>6.3f} {row.chars_shown:>6.0f}")
    print("place of the first relevant chunk (- = not in the first 20):")
    for row in rows:
        print(f"  {row.method:<32}", " ".join(f"{q}:{place if place else '-'}" for q, place in row.ranks.items()))


def main() -> None:
    require_eval_database()
    raw = json.loads((DOCUMENTS / "questions.json").read_text(encoding="utf-8"))["questions"]
    questions = answerable_questions(raw)
    delete_documents(USER)
    try:
        counts = load_documents(USER, caching(partial(embed_documents, model=MODEL)))
        print(f"{len(counts)} PDFs saved as documents of a synthetic user, {sum(counts.values())} chunks, {len(questions)} questions, top {TOP}")
        rows = [measure(method, questions, make_retriever(method.mode, MODEL, USER, documents=True)) for method in METHODS]
    finally:
        delete_documents(USER)
    print_table(rows, len(questions))
    best = winner(rows)
    print("winner:", best.method)
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"pdf-search-{datetime.now():%Y%m%d-%H%M}.json"
    payload = {"top": TOP, "depth": DEPTH, "model": MODEL, "max_chars": MAX_CHARS, "chunks": sum(counts.values()), "questions": [q.id for q in questions],
               "winner": best.method, "rows": [asdict(row) for row in rows]}
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"written to {path}")


if __name__ == "__main__":
    main()

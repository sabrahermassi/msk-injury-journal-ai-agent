"""Search over notes and PDFs, with a real Postgres (docker compose up -d). Documents and chunks are inserted by hand with
small vectors, as in test_retrieve.py. Without DATABASE_URL these tests are skipped."""

import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

import pytest

from app.ask_notes.answer import notes_talk_about
from app.ask_notes.exact_path import with_exact_filters
from app.ask_notes.retrieve import DocumentFilters, retrieve
from app.ask_notes.setup_db import setup_db
from app.core.db import connect
from app.rag_evals.bm25 import BM25Retriever
from app.rag_evals.retrievers import VectorRetriever, make_retriever
from app.core.search_filters import SearchFilters

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")

MODEL = "nomic-embed-text"


def vector(x: float, y: float) -> list[float]:
    return [x, y] + [0.0] * 766


@dataclass
class Saved:
    user: str
    other_user: str


# (doctor, doc_date, body_part, title, [(page, section, text, vector)])
DOCUMENTS = [
    ("Dr. Nora Halloway", date(2024, 3, 12), "left knee", "01-knee-consultation.pdf",
     [(1, "Diagnosis", "Suspected medial meniscus strain of the left knee.", vector(0.9, 0.1)),
      (2, "Plan", "Return in four weeks for review.", vector(0.5, 0.5))]),
    ("Dr. Ines Marlow", date(2025, 1, 14), "wrist", "04-wrist-report.pdf",
     [(1, "Findings", "Wrist sprain, splint for two weeks.", vector(0.0, 1.0))]),
]


def save_document(conn: object, user_id: str, doctor: str, day: date, body_part: str, title: str, chunks: list[tuple[int, str, str, list[float]]]) -> int:
    row = conn.execute(  # type: ignore[attr-defined]
        "INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count, doc_date, doctor, body_part)"
        " VALUES (%s, %s, 'data/docs/none', %s, 2, %s, %s, %s) RETURNING id",
        (user_id, str(uuid.uuid4()), title, day, doctor, body_part),
    ).fetchone()
    assert row is not None
    for position, (page, section, text, vec) in enumerate(chunks):
        conn.execute(  # type: ignore[attr-defined]
            "INSERT INTO chunks (document_id, position, page, section_title, text, embedding, embed_model)"
            " VALUES (%s, %s, %s, %s, %s, %s::vector, %s)",
            (row[0], position, page, section, text, str(vec), MODEL),
        )
    return int(row[0])


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> Iterator[Saved]:
    """One user with a note and two PDFs, and another user with a PDF that matches the question exactly."""
    monkeypatch.setattr("app.ask_notes.retrieve.embed_query", lambda text, model: vector(1.0, 0.0))
    setup_db()
    user, other = f"test-{uuid.uuid4()}", f"test-{uuid.uuid4()}"
    with connect() as conn:
        note = conn.execute(
            "INSERT INTO notes (user_id, content_hash, text, body_part, severity, note_date) VALUES (%s, %s, %s, 'knee', 4, %s) RETURNING id",
            (user, str(uuid.uuid4()), "knee pain after running; Dr. Halloway said rest", date(2026, 3, 3)),
        ).fetchone()
        assert note is not None
        conn.execute(
            "INSERT INTO chunks (note_id, position, start_offset, end_offset, text, embedding, embed_model)"
            " VALUES (%s, 0, 0, 20, 'knee pain after running; Dr. Halloway said rest', %s::vector, %s)",
            (note[0], str(vector(1.0, 0.0)), MODEL),
        )
        for doctor, day, body_part, title, chunks in DOCUMENTS:
            save_document(conn, user, doctor, day, body_part, title, chunks)
        save_document(conn, other, "Dr. Nora Halloway", date(2024, 3, 12), "left knee", "someone-else.pdf",
                      [(1, "Diagnosis", "Another person's left knee strain, identical question words.", vector(1.0, 0.0))])
    yield Saved(user, other)
    with connect() as conn:
        conn.execute("DELETE FROM notes WHERE user_id = ANY(%s)", ([user, other],))
        conn.execute("DELETE FROM documents WHERE user_id = ANY(%s)", ([user, other],))


def texts(chunks: list) -> list[str]:  # type: ignore[type-arg]
    return [chunk.text for chunk in chunks]


def test_a_search_for_notes_only_never_returns_a_pdf_chunk(saved: Saved) -> None:
    chunks = retrieve("knee", MODEL, None, 10, user_id=saved.user)
    assert [c.note_id is not None and c.document_id is None for c in chunks] == [True]


def test_with_documents_the_pdf_chunks_are_ranked_with_the_notes_and_carry_their_page_section_and_title(saved: Saved) -> None:
    chunks = retrieve("knee", MODEL, None, 10, user_id=saved.user, documents=True)
    assert len(chunks) == 4  # the note, three PDF chunks
    pdf = next(c for c in chunks if c.text.startswith("Suspected"))
    assert (pdf.note_id, pdf.start, pdf.end) == (None, None, None)
    assert (pdf.document_id is not None, pdf.page, pdf.section_title, pdf.title) == (True, 1, "Diagnosis", "01-knee-consultation.pdf")
    assert (pdf.note_date, pdf.body_part, pdf.severity) == (date(2024, 3, 12), "left knee", None)
    assert [c.score for c in chunks] == sorted((c.score for c in chunks), reverse=True)


def test_both_searches_return_the_doctor_saved_with_a_pdf_and_none_for_a_note(saved: Saved) -> None:
    vector_search = retrieve("knee", MODEL, None, 10, user_id=saved.user, documents=True)
    keyword_search = BM25Retriever(MODEL, saved.user, documents=True).search("knee strain running", 10)
    for chunks in (vector_search, keyword_search):
        assert {(c.document_id is None, c.doctor) for c in chunks if c.body_part != "wrist"} == {(True, None), (False, "Dr. Nora Halloway")}


def test_another_users_pdf_is_never_returned_by_the_vector_search(saved: Saved) -> None:
    chunks = retrieve("knee", MODEL, None, 10, user_id=saved.user, documents=True)
    assert not any("Another person" in c.text for c in chunks)
    mine = retrieve("knee", MODEL, None, 10, user_id=saved.other_user, documents=True)
    assert texts(mine) == ["Another person's left knee strain, identical question words."]


def test_another_users_pdf_is_never_returned_by_the_keyword_search(saved: Saved) -> None:
    chunks = BM25Retriever(MODEL, saved.user, documents=True).search("left knee strain", 10)
    assert chunks and not any("Another person" in c.text for c in chunks)
    mine = BM25Retriever(MODEL, saved.other_user, documents=True).search("left knee strain", 10)
    assert texts(mine) == ["Another person's left knee strain, identical question words."]


def test_the_keyword_search_finds_a_pdf_chunk_only_when_asked_to(saved: Saved) -> None:
    assert BM25Retriever(MODEL, saved.user).search("meniscus", 10) == []
    found = BM25Retriever(MODEL, saved.user, documents=True).search("meniscus", 10)
    assert [(c.page, c.section_title, c.title) for c in found] == [(1, "Diagnosis", "01-knee-consultation.pdf")]


def test_the_keyword_search_finds_a_pdf_chunk_by_its_section_title_and_returns_its_own_text(saved: Saved) -> None:
    [found] = BM25Retriever(MODEL, saved.user, documents=True).search("plan", 10)
    assert (found.section_title, found.text) == ("Plan", "Return in four weeks for review.")  # "plan" is only in the title


def test_a_doctor_filter_narrows_the_pdfs_and_leaves_the_notes_alone(saved: Saved) -> None:
    chunks = retrieve("knee", MODEL, DocumentFilters(doctor="Marlow"), 10, user_id=saved.user, documents=True)
    assert sorted(texts(chunks)) == sorted(["Wrist sprain, splint for two weeks.", "knee pain after running; Dr. Halloway said rest"])


def test_a_doctor_filter_matches_the_last_name_as_a_whole_word(saved: Saved) -> None:
    for name in ("Marl", "arlow"):  # part of "Marlow" is not Marlow
        chunks = retrieve("knee", MODEL, DocumentFilters(doctor=name), 10, user_id=saved.user, documents=True)
        assert texts(chunks) == ["knee pain after running; Dr. Halloway said rest"]
    kept = retrieve("knee", MODEL, DocumentFilters(doctor="marlow"), 10, user_id=saved.user, documents=True)  # any case
    assert "Wrist sprain, splint for two weeks." in texts(kept)


def test_a_date_range_narrows_the_pdfs_by_doc_date_and_leaves_the_notes_alone(saved: Saved) -> None:
    march = DocumentFilters(doc_date_from=date(2024, 3, 1), doc_date_to=date(2024, 3, 31))
    chunks = retrieve("knee", MODEL, march, 10, user_id=saved.user, documents=True)
    assert sorted(texts(chunks)) == sorted([
        "Suspected medial meniscus strain of the left knee.", "Return in four weeks for review.", "knee pain after running; Dr. Halloway said rest",
    ])  # the 2026 note is still there although it is outside March 2024


def test_a_plain_date_filter_applies_to_notes_and_pdfs_alike(saved: Saved) -> None:
    chunks = retrieve("knee", MODEL, SearchFilters(date_from=date(2025, 1, 1), date_to=date(2025, 12, 31)), 10, user_id=saved.user, documents=True)
    assert texts(chunks) == ["Wrist sprain, splint for two weeks."]


def test_a_severity_filter_leaves_pdfs_out_because_they_have_no_severity(saved: Saved) -> None:
    chunks = retrieve("knee", MODEL, SearchFilters(min_severity=1), 10, user_id=saved.user, documents=True)
    assert [c.document_id for c in chunks] == [None]


def test_a_body_part_filter_applies_to_notes_and_pdfs(saved: Saved) -> None:
    chunks = retrieve("knee", MODEL, SearchFilters(body_part="knee"), 10, user_id=saved.user, documents=True)
    assert len(chunks) == 3 and not any("Wrist" in c.text for c in chunks)  # the note and the two left-knee chunks


def test_the_retrievers_the_answer_uses_search_both_and_the_ones_the_agent_uses_search_notes(saved: Saved) -> None:
    assert [c.document_id is None for c in VectorRetriever(MODEL, saved.user).search("knee", 10)] == [True]
    both = make_retriever("weighted-0.7", MODEL, saved.user, documents=True).search("knee", 10)
    assert any(c.document_id is not None for c in both) and any(c.note_id is not None for c in both)


def test_the_exact_path_finds_the_users_doctor_and_never_another_users(saved: Saved) -> None:
    narrowed = with_exact_filters("What did Dr. Halloway say?", None, saved.user, MODEL)
    assert isinstance(narrowed, DocumentFilters) and narrowed.doctor == "Halloway"
    chunks = retrieve("knee", MODEL, narrowed, 10, user_id=saved.user, documents=True)
    assert not any("Another person" in c.text for c in chunks) and not any("Wrist" in c.text for c in chunks)


def test_the_exact_path_with_a_month_that_has_no_pdf_gives_back_the_callers_filters(saved: Saved) -> None:
    caller = SearchFilters(body_part="knee")
    assert with_exact_filters("What was written in June 2019?", caller, saved.user, MODEL) is caller
    assert with_exact_filters("What did Dr. Nobody say?", caller, saved.user, MODEL) is caller


def test_the_exact_path_counts_only_this_users_pdfs(saved: Saved) -> None:
    """Only the other user has a document in this month for this doctor: this user must not be narrowed by it."""
    with connect() as conn:
        conn.execute("UPDATE documents SET doc_date = '2030-06-15' WHERE user_id = %s", (saved.other_user,))
    assert with_exact_filters("What did Dr. Halloway write in June 2030?", None, saved.user, MODEL) is None


def test_a_question_only_a_pdf_answers_is_not_called_out_of_scope(saved: Saved) -> None:
    """The user who has only a PDF: the check that rescues a question the small model called out of scope must see it too."""
    assert notes_talk_about("knee", MODEL, None, saved.other_user) is True
    assert notes_talk_about("knee", MODEL, None, f"nobody-{uuid.uuid4()}") is False

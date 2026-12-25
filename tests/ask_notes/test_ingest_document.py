"""Saving a document: the pipeline, the files, the routes. The fake PDFs are invented; the models are faked; no Ollama.

The first group needs no database. The second needs Postgres (docker compose up -d) and is skipped without DATABASE_URL: it uses
its own users ("test-...") and a temporary folder in place of data/docs/, and deletes its rows after.
"""

import logging
import os
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.agent import router as agent_router
from app.api import app
from tests.conftest import TEST_USER
from app.ask_notes import ingest_document as ingest
from app.ask_notes.ingest_document import (
    Document,
    DocumentFieldValues,
    FileNotDeleted,
    delete_document,
    document_file,
    file_hash,
    fix_document_fields,
    ingest_document,
    list_documents,
)
from app.ask_notes.pdf_check import REFUSALS, PdfRefused, PdfText
from app.ask_notes.documents_router import LONG_MAX, NAME_MAX
from app.ask_notes.pdf_fields import DocumentFields, FieldsFailed
from app.ask_notes.retrieve import retrieve
from app.ask_notes.setup_db import setup_db
from app.core.db import connect
from app.core.model_call import ModelUnavailableError

FAKE_PDFS = Path(__file__).parents[2] / "eval" / "redesign" / "documents"
MODEL = "nomic-embed-text"
FIELDS = DocumentFields(doc_date="2024-03-12", doctor="Dr. Priya Venn", clinic="St. Aldwin", diagnosis="Suspected medial meniscus strain.",
                        medications=None, follow_ups=None, body_part="left knee", doc_type="report")
client = TestClient(app, base_url="http://localhost")


def pdf(name: str = "01-knee-consultation.pdf") -> bytes:
    return (FAKE_PDFS / name).read_bytes()


class Models:
    """Fake models that count their calls and remember what the embedding model was given."""

    def __init__(self) -> None:
        self.fields_calls = 0
        self.embedded: list[str] = []
        self.fields = [FIELDS]

    def fields_of(self, chunks: Any) -> DocumentFields:
        self.fields_calls += 1
        return self.fields[min(self.fields_calls, len(self.fields)) - 1]

    def embed(self, texts: list[str], model: str) -> list[list[float]]:
        self.embedded += texts
        return [[1.0] + [0.0] * 767 for _ in texts]


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Models:
    fake = Models()
    monkeypatch.setattr(ingest, "fields_of", fake.fields_of)
    monkeypatch.setattr(ingest, "embed_documents", fake.embed)
    monkeypatch.setattr(ingest, "DOCS_DIR", tmp_path / "docs")
    return fake


# ---------- no database ----------

def test_the_title_is_text_only_never_a_path_and_never_empty() -> None:
    assert ingest.clean_title("../../etc/passwd.pdf") == "passwd.pdf"
    assert ingest.clean_title("C:\\Users\\me\\report.pdf") == "report.pdf"
    assert ingest.clean_title("a\x00b.pdf") == "ab.pdf"
    assert ingest.clean_title(None) == ingest.clean_title("   ") == ingest.NO_TITLE
    assert len(ingest.clean_title("x" * 1000 + ".pdf")) == ingest.TITLE_MAX


def test_the_same_bytes_are_the_same_hash_and_the_path_is_built_from_it() -> None:
    assert file_hash(b"%PDF-1.4 a") == file_hash(b"%PDF-1.4 a") != file_hash(b"%PDF-1.4 b")
    sha = file_hash(b"x")
    assert ingest.final_path(sha).name == f"{sha}.pdf" and ingest.stored_path(sha) == f"data/docs/{sha}.pdf"


def test_a_repeat_upload_lists_the_blank_pages_again_from_the_file_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "saved_document", lambda sha, embed_model, user_id: (document(), 3))
    monkeypatch.setattr(ingest, "final_path", lambda sha: Path(__file__))  # the file exists: nothing is written
    monkeypatch.setattr(ingest, "check_pdf_isolated", lambda data: PdfText(pages=["a", ""], blank_pages=[2], layout=[]))
    result = ingest.ingest_document(b"%PDF-1.4 x", "a.pdf", MODEL, user_id="test-user")
    assert not result.created and result.blank_pages == [2]


def test_a_repeat_upload_still_answers_with_the_saved_document_when_the_blank_page_check_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def too_slow(data: bytes) -> PdfText:
        raise PdfRefused("unreadable")

    monkeypatch.setattr(ingest, "saved_document", lambda sha, embed_model, user_id: (document(), 3))
    monkeypatch.setattr(ingest, "final_path", lambda sha: Path(__file__))
    monkeypatch.setattr(ingest, "check_pdf_isolated", too_slow)
    result = ingest.ingest_document(b"%PDF-1.4 x", "a.pdf", MODEL, user_id="test-user")
    assert not result.created and result.document.id == 3 and result.blank_pages == []


def test_a_written_file_replaces_its_temporary_name_and_leaves_no_other_file(models: Models) -> None:
    path = ingest.final_path("a" * 64)
    ingest.write_file(path, b"%PDF-1.4 x")
    assert path.read_bytes() == b"%PDF-1.4 x"
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_startup_removes_old_leftover_temporary_files_and_keeps_new_ones_and_final_files(models: Models) -> None:
    ingest.write_file(ingest.final_path("b" * 64), b"%PDF-1.4 x")
    old, new = ingest.DOCS_DIR / f"{'b' * 64}.1234.tmp", ingest.DOCS_DIR / f"{'b' * 64}.5678.tmp"
    old.write_bytes(b"half")
    new.write_bytes(b"running")
    os.utime(old, (0, 0))
    ingest.remove_leftover_temporary_files()
    assert sorted(p.name for p in ingest.DOCS_DIR.iterdir()) == [new.name, f"{'b' * 64}.pdf"]


def test_startup_skips_a_temporary_file_that_disappears_after_the_listing(models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    ingest.DOCS_DIR.mkdir(parents=True, exist_ok=True)
    gone = ingest.DOCS_DIR / f"{'c' * 64}.1.tmp"
    gone.write_bytes(b"half")
    real_stat = Path.stat

    def stat_after_removal(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if self == gone:
            raise FileNotFoundError(self)
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_after_removal)
    ingest.remove_leftover_temporary_files()  # must not raise


def test_a_text_pdf_with_no_chunks_is_refused_before_any_model_runs(models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "chunk_pdf", lambda layout: [])
    with pytest.raises(PdfRefused) as refused:
        ingest.read_and_embed(pdf(), MODEL)
    assert refused.value.code == "unreadable" and models.embedded == []
def test_startup_skips_a_leftover_file_that_another_process_removed_first(models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    class ListedThenRemoved:
        def is_dir(self) -> bool:
            return True

        def glob(self, pattern: str) -> list[Path]:
            return [Path(f"/no/such/dir/{'c' * 64}.1234.tmp")]  # listed, but the other process deleted it before stat()

    monkeypatch.setattr(ingest, "DOCS_DIR", ListedThenRemoved())
    ingest.remove_leftover_temporary_files()  # must not raise FileNotFoundError


def test_the_header_is_embedded_but_never_saved_in_the_chunk_text(models: Models) -> None:
    _, _, fields, chunks = ingest.read_and_embed(pdf(), MODEL)
    assert fields == FIELDS and chunks
    assert all(text.startswith("Report 2024-03-12 | Dr. Priya Venn") for text in models.embedded)
    assert all("Dr. Priya Venn |" not in text and not text.startswith("Report 2024-03-12 |") for _, _, text, _ in chunks)
    assert [page for page, *_ in chunks] == sorted(page for page, *_ in chunks)  # in document order


def test_the_pages_with_no_text_are_returned_for_the_upload_result(models: Models) -> None:
    _, blank_pages, _, chunks = ingest.read_and_embed(pdf("13-partly-scanned.pdf"), MODEL)
    assert blank_pages == [2] and chunks
    assert ingest.read_and_embed(pdf(), MODEL)[1] == []


def test_chunks_are_embedded_in_batches(models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "EMBED_BATCH", 1)
    calls: list[int] = []

    def counting(texts: list[str], model: str) -> list[list[float]]:
        calls.append(len(texts))
        return models.embed(texts, model)

    monkeypatch.setattr(ingest, "embed_documents", counting)
    ingest.read_and_embed(pdf("11-knee-long-report.pdf"), MODEL)
    assert len(calls) > 1 and set(calls) == {1}


def test_a_scan_is_refused_before_any_model_runs(models: Models) -> None:
    with pytest.raises(PdfRefused) as refused:
        ingest.read_and_embed(pdf("12-scanned.pdf"), MODEL)
    assert refused.value.code == "no_text" and models.fields_calls == 0 and models.embedded == []


def test_a_model_that_fails_twice_is_fields_failed_and_ollama_down_is_model_down(models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(chunks: Any) -> DocumentFields:
        raise FieldsFailed()

    monkeypatch.setattr(ingest, "fields_of", failing)
    with pytest.raises(PdfRefused) as refused:
        ingest.read_and_embed(pdf(), MODEL)
    assert refused.value.code == "fields_failed"

    def down(texts: list[str], model: str) -> list[list[float]]:
        raise ModelUnavailableError()

    monkeypatch.setattr(ingest, "fields_of", models.fields_of)
    monkeypatch.setattr(ingest, "embed_documents", down)
    with pytest.raises(PdfRefused) as refused:
        ingest.read_and_embed(pdf(), MODEL)
    assert refused.value.code == "model_down"
    assert {code: REFUSALS[code][0] for code in ("fields_failed", "model_down", "save_failed")} == {"fields_failed": 503, "model_down": 503, "save_failed": 500}


def test_a_refusal_is_raised_by_the_cheap_checks_before_the_database(models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "saved_document", lambda *args: pytest.fail("the database should not be asked"))
    for data, code in ((b"", "empty"), (b"PK\x03\x04 zip", "not_pdf")):
        with pytest.raises(PdfRefused) as refused:
            ingest_document(data, "a.pdf", MODEL, user_id="test-user")
        assert refused.value.code == code


# ---------- the routes, with the store faked: no database, and never the real user's rows ----------

def document(**changes: Any) -> Document:
    base: dict[str, Any] = dict(id=3, title="a.pdf", page_count=1, doc_date=date(2024, 3, 12), doctor=None, clinic=None, diagnosis=None,
                                medications=None, follow_ups=None, body_part=None, doc_type=None)
    return Document.model_validate({**base, **changes})


FIX_BODY: dict[str, Any] = dict(doc_date="2024-03-12", doctor="Dr. X", clinic=None, diagnosis="d", medications=None, follow_ups=None,
                                body_part="left knee", doc_type="report")


def test_the_list_route_wraps_the_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.ask_notes.documents_router.list_documents", lambda user_id: [document()])
    response = client.get("/documents")
    assert response.status_code == 200 and response.json()["documents"][0]["id"] == 3 and response.json()["documents"][0]["title"] == "a.pdf"


def test_the_fix_route_needs_all_eight_fields_and_rejects_unknown_ones_and_a_bad_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.ask_notes.documents_router.fix_document_fields", lambda document_id, fields, user_id: document(id=document_id))
    monkeypatch.setattr("app.ask_notes.documents_router.get_document", lambda document_id, user_id: document(id=document_id))
    assert client.put("/documents/3/fields", json=FIX_BODY).status_code == 200
    # a missing one would clear it
    assert client.put("/documents/3/fields", json={k: v for k, v in FIX_BODY.items() if k != "clinic"}).status_code == 422
    assert client.put("/documents/3/fields", json={**FIX_BODY, "patient": "Alex"}).status_code == 422
    assert client.put("/documents/3/fields", json={**FIX_BODY, "doc_type": "scan"}).status_code == 422
    assert client.put("/documents/3/fields", json={**FIX_BODY, "doc_date": "2024-02-30"}).status_code == 422
    too_long = client.put("/documents/3/fields", json={**FIX_BODY, "doctor": "x" * (NAME_MAX + 1)})
    assert too_long.status_code == 422 and too_long.json()["detail"]["code"] == "too_long"
    assert client.put("/documents/3/fields", json={**FIX_BODY, "diagnosis": "x" * (LONG_MAX + 1)}).status_code == 422
    assert client.put("/documents/3/fields", json={**FIX_BODY, "doctor": "a\x00b"}).status_code == 422
    assert client.put("/documents/0/fields", json=FIX_BODY).status_code == 422
    assert client.put("/documents/abc/fields", json=FIX_BODY).status_code == 422


def test_a_value_saved_longer_than_the_limit_stays_while_another_field_is_edited(monkeypatch: pytest.MonkeyPatch) -> None:
    long_clinic = "x" * (NAME_MAX + 50)
    monkeypatch.setattr("app.ask_notes.documents_router.get_document", lambda document_id, user_id: document(id=document_id, clinic=long_clinic))
    monkeypatch.setattr("app.ask_notes.documents_router.fix_document_fields", lambda document_id, fields, user_id: document(id=document_id, clinic=fields.clinic))
    body = {**FIX_BODY, "doc_date": "2024-04-01", "clinic": long_clinic}
    assert client.put("/documents/3/fields", json=body).status_code == 200  # only the date changed
    assert client.put("/documents/3/fields", json={**body, "clinic": long_clinic + "y"}).status_code == 422  # a new, longer value


def test_a_missing_document_is_404_before_any_limit_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.ask_notes.documents_router.get_document", lambda document_id, user_id: None)
    assert client.put("/documents/9/fields", json={**FIX_BODY, "doctor": "x" * (NAME_MAX + 1)}).status_code == 404


def test_the_fix_route_turns_blank_text_into_unknown_and_a_missing_document_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[DocumentFieldValues] = []

    def fake_fix(document_id: int, fields: DocumentFieldValues, user_id: str) -> Document | None:
        seen.append(fields)
        return None if document_id == 9 else document(id=document_id)

    monkeypatch.setattr("app.ask_notes.documents_router.fix_document_fields", fake_fix)
    monkeypatch.setattr("app.ask_notes.documents_router.get_document", lambda document_id, user_id: None if document_id == 9 else document(id=document_id))
    assert client.put("/documents/3/fields", json={**FIX_BODY, "doctor": "   "}).status_code == 200 and seen[0].doctor is None
    missing = client.put("/documents/9/fields", json=FIX_BODY)
    assert missing.status_code == 404 and missing.json() == {"detail": "Document not found."}


def test_the_file_route_serves_only_application_pdf_with_a_name_that_is_not_the_original(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    saved = tmp_path / "saved.pdf"
    saved.write_bytes(pdf())
    monkeypatch.setattr("app.ask_notes.documents_router.document_file", lambda document_id, user_id: saved)
    response = client.get("/documents/12/file")
    assert response.status_code == 200 and response.content == pdf()
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == 'inline; filename="document-12.pdf"'
    assert response.headers["x-content-type-options"] == "nosniff"


def test_the_file_route_says_not_found_or_file_missing_and_rejects_a_bad_id(monkeypatch: pytest.MonkeyPatch) -> None:
    results: list[Any] = [None, "missing"]
    monkeypatch.setattr("app.ask_notes.documents_router.document_file", lambda document_id, user_id: results.pop(0))
    assert client.get("/documents/12/file").json() == {"detail": "Document not found."}
    missing = client.get("/documents/12/file")
    assert missing.status_code == 404 and missing.json() == {"detail": "The file is missing. Upload it again."}
    assert client.get("/documents/0/file").status_code == 422


# ---------- with Postgres ----------

@pytest.fixture
def forgotten(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The user, each time their chats are told to forget."""
    calls: list[str] = []
    monkeypatch.setattr(agent_router.conversations, "forget_memories", calls.append)
    return calls


def test_the_delete_route_answers_204_and_the_chats_forget(monkeypatch: pytest.MonkeyPatch, forgotten: list[str]) -> None:
    monkeypatch.setattr("app.ask_notes.documents_router.delete_document", lambda document_id, user_id: document_id == 3)
    response = client.delete("/documents/3")
    assert response.status_code == 204 and response.content == b"" and forgotten == [TEST_USER]


def test_a_delete_that_fails_clears_no_chat(monkeypatch: pytest.MonkeyPatch, forgotten: list[str]) -> None:
    def stuck(document_id: int, user_id: str) -> bool:
        raise FileNotDeleted

    monkeypatch.setattr("app.ask_notes.documents_router.delete_document", lambda document_id, user_id: False)
    assert client.delete("/documents/4").status_code == 404 and client.delete("/documents/0").status_code == 422
    monkeypatch.setattr("app.ask_notes.documents_router.delete_document", stuck)
    response = client.delete("/documents/3")
    assert response.status_code == 503 and "was not deleted" in response.json()["detail"] and "Try again" in response.json()["detail"]
    assert forgotten == []


needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")


def new_user() -> Iterator[str]:
    setup_db()
    name = f"test-{uuid.uuid4()}"
    yield name
    with connect() as conn:
        conn.execute("DELETE FROM documents WHERE user_id = %s", (name,))  # its chunks go with it (ON DELETE CASCADE)


@pytest.fixture
def user() -> Iterator[str]:
    yield from new_user()


@pytest.fixture
def other_user() -> Iterator[str]:
    yield from new_user()


def rows(sql: str, *params: object) -> list[tuple[Any, ...]]:
    with connect() as conn:
        return conn.execute(sql, params).fetchall()


@needs_db
def test_a_document_and_all_its_chunks_are_saved_together_with_page_and_section(models: Models, user: str) -> None:
    result = ingest_document(pdf(), "knee.pdf", MODEL, user)
    assert result.created and result.chunks > 0 and result.document.title == "knee.pdf" and result.document.doctor == "Dr. Priya Venn"
    saved = rows("SELECT document_id, note_id, page, start_offset, count(*) OVER () FROM chunks WHERE document_id = %s", result.document.id)
    assert len(saved) == result.chunks and all(row[0] == result.document.id and row[1] is None and row[2] >= 1 and row[3] is None for row in saved)
    assert ingest.final_path(file_hash(pdf())).read_bytes() == pdf()
    assert [p.suffix for p in ingest.DOCS_DIR.iterdir()] == [".pdf"]  # no temporary file left


@needs_db
def test_the_same_file_again_changes_nothing_and_reads_nothing(models: Models, user: str) -> None:
    first = ingest_document(pdf(), "knee.pdf", MODEL, user)
    reads, embedded = models.fields_calls, len(models.embedded)
    again = ingest_document(pdf(), "other-name.pdf", MODEL, user)
    assert not again.created and again.document.id == first.document.id and again.chunks == first.chunks
    assert (models.fields_calls, len(models.embedded)) == (reads, embedded) and again.document.title == "knee.pdf"


@needs_db
def test_a_missing_final_file_is_written_again_by_the_next_upload(models: Models, user: str) -> None:
    ingest_document(pdf(), "knee.pdf", MODEL, user)
    ingest.final_path(file_hash(pdf())).unlink()
    assert not ingest_document(pdf(), "knee.pdf", MODEL, user).created
    assert ingest.final_path(file_hash(pdf())).read_bytes() == pdf()


@needs_db
def test_two_uploads_at_the_same_moment_save_one_document_and_one_set_of_chunks(
    models: Models, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = ingest_document(pdf(), "knee.pdf", MODEL, user)
    monkeypatch.setattr(ingest, "saved_document", lambda *args: None)  # both passed the hash check before either committed
    second = ingest_document(pdf(), "knee.pdf", MODEL, user)
    assert not second.created and second.document.id == first.document.id
    assert rows("SELECT count(*) FROM documents WHERE user_id = %s", user)[0][0] == 1
    assert rows("SELECT count(*) FROM chunks WHERE document_id = %s", first.document.id)[0][0] == first.chunks
    assert [p.suffix for p in ingest.DOCS_DIR.iterdir()] == [".pdf"]


@needs_db
def test_another_user_has_their_own_copy_and_cannot_see_fix_or_open_this_one(models: Models, user: str, other_user: str) -> None:
    mine = ingest_document(pdf(), "knee.pdf", MODEL, user)
    theirs = ingest_document(pdf(), "knee.pdf", MODEL, other_user)
    assert theirs.created and theirs.document.id != mine.document.id
    assert [d.id for d in list_documents(user)] == [mine.document.id]
    values = DocumentFieldValues(**{**FIX_BODY, "doc_date": date(2024, 3, 12)})
    assert fix_document_fields(mine.document.id, values, other_user) is None
    assert document_file(mine.document.id, other_user) is None
    assert document_file(mine.document.id, user) == ingest.final_path(file_hash(pdf()))


@needs_db
def test_each_pdf_action_writes_one_audit_row_without_its_text(models: Models, user: str) -> None:
    saved = ingest_document(pdf(), "MARKED-knee.pdf", MODEL, user).document.id
    ingest_document(pdf(), "MARKED-knee.pdf", MODEL, user)  # already there: nothing was saved
    assert document_file(saved, user) is not None
    values = DocumentFieldValues(**{**FIX_BODY, "doc_date": None, "doctor": "Dr MARKED"})
    assert fix_document_fields(saved, values, user) is not None
    assert delete_document(saved, user)
    found = rows("SELECT action, thing_id, audit_log::text FROM audit_log WHERE user_id = %s ORDER BY id", user)
    assert [row[:2] for row in found] == [(action, str(saved)) for action in ("pdf_saved", "pdf_opened", "fields_corrected", "pdf_deleted")]
    assert "MARKED" not in str(found)


@needs_db
def test_a_pdf_is_not_opened_when_its_audit_row_cannot_be_saved(models: Models, user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = ingest_document(pdf(), "knee.pdf", MODEL, user).document.id

    def broken(*args: object, **kwargs: object) -> None:
        raise psycopg.OperationalError("connection failed")

    monkeypatch.setattr("app.core.audit.record", broken)
    with pytest.raises(psycopg.OperationalError):
        document_file(saved, user)


@needs_db
def test_the_list_is_newest_date_first_then_no_date_then_newest_upload(models: Models, user: str) -> None:
    undated = FIELDS.model_copy(update={"doc_date": None})
    models.fields = [FIELDS.model_copy(update={"doc_date": "2023-01-05"}), undated, FIELDS.model_copy(update={"doc_date": "2024-06-01"}), undated]
    ids = [ingest_document(pdf(name), name, MODEL, user).document.id
           for name in ("01-knee-consultation.pdf", "02-shoulder-letter.pdf", "03-lab-results.pdf", "04-physio-ankle-caps.pdf")]
    assert [d.id for d in list_documents(user)] == [ids[2], ids[0], ids[3], ids[1]]


@needs_db
def test_fixing_the_fields_changes_only_the_eight_fields(models: Models, user: str) -> None:
    saved = ingest_document(pdf(), "knee.pdf", MODEL, user)
    before = rows("SELECT id, text, page FROM chunks WHERE document_id = %s ORDER BY position", saved.document.id)
    fixed = fix_document_fields(saved.document.id, DocumentFieldValues(doc_date=None, doctor=None, clinic="New Clinic", diagnosis=None,
                                medications="Naproxen 500 mg", follow_ups=None, body_part="right knee", doc_type="letter"), user)
    assert fixed is not None and fixed.title == "knee.pdf" and fixed.doc_date is None and fixed.doctor is None
    assert (fixed.clinic, fixed.medications, fixed.body_part, fixed.doc_type) == ("New Clinic", "Naproxen 500 mg", "right knee", "letter")
    assert rows("SELECT id, text, page FROM chunks WHERE document_id = %s ORDER BY position", saved.document.id) == before


@needs_db
def test_a_disk_failure_before_the_commit_saves_nothing(models: Models, user: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "a-file").write_text("not a folder")
    monkeypatch.setattr(ingest, "DOCS_DIR", tmp_path / "a-file" / "docs")  # a folder cannot be made inside a file
    with pytest.raises(PdfRefused) as refused:
        ingest_document(pdf(), "knee.pdf", MODEL, user)
    assert refused.value.code == "save_failed"
    assert rows("SELECT count(*) FROM documents WHERE user_id = %s", user)[0][0] == 0


@needs_db
def test_a_file_that_cannot_be_renamed_after_the_commit_leaves_a_saved_document(
    models: Models, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(source: object, target: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr("os.replace", broken)
    saved = ingest_document(pdf(), "knee.pdf", MODEL, user)
    assert saved.created and [d.id for d in list_documents(user)] == [saved.document.id]
    assert document_file(saved.document.id, user) == "missing"
    assert list(ingest.DOCS_DIR.glob("*.tmp")) == []  # its own temporary file is removed


@needs_db
def test_the_logs_hold_ids_and_counts_never_the_title_or_the_text(
    models: Models, user: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        saved = ingest_document(pdf(), "secret-title.pdf", MODEL, user)
        ingest_document(pdf(), "secret-title.pdf", MODEL, user)
        with pytest.raises(PdfRefused):
            ingest_document(pdf("12-scanned.pdf"), "secret-scan.pdf", MODEL, user)
    chunk_text = rows("SELECT text FROM chunks WHERE document_id = %s LIMIT 1", saved.document.id)[0][0]
    assert "secret-title" not in caplog.text and "secret-scan" not in caplog.text and chunk_text[:40] not in caplog.text
    assert "Dr. Priya Venn" not in caplog.text and "meniscus" not in caplog.text


# ---------- delete ----------

def saved_rows(document_id: int) -> tuple[int, int]:
    """How many rows the document and its chunks have."""
    return (rows("SELECT count(*) FROM documents WHERE id = %s", document_id)[0][0],
            rows("SELECT count(*) FROM chunks WHERE document_id = %s", document_id)[0][0])


@needs_db
def test_a_deleted_document_takes_its_chunks_and_its_file_and_can_be_uploaded_again(
    models: Models, user: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("app.ask_notes.retrieve.embed_query", lambda text, model: [1.0] + [0.0] * 767)
    first = ingest_document(pdf(), "knee.pdf", MODEL, user).document
    assert retrieve("knee", MODEL, user_id=user, documents=True)  # search finds it before the delete
    with caplog.at_level(logging.INFO):
        assert delete_document(first.id, user)
    assert f"document {first.id} deleted" in caplog.text and "knee.pdf" not in caplog.text
    assert saved_rows(first.id) == (0, 0) and list(ingest.DOCS_DIR.iterdir()) == []
    assert list_documents(user) == [] and retrieve("knee", MODEL, user_id=user, documents=True) == []
    assert not delete_document(first.id, user)  # already gone

    again = ingest_document(pdf(), "knee.pdf", MODEL, user)
    assert again.created and again.document.id != first.id and ingest.final_path(file_hash(pdf())).is_file()


@needs_db
def test_another_users_document_stays_and_a_shared_file_goes_with_its_last_document(models: Models, user: str, other_user: str) -> None:
    mine, theirs = (ingest_document(pdf(), "knee.pdf", MODEL, owner).document for owner in (user, other_user))
    path = ingest.final_path(file_hash(pdf()))
    assert not delete_document(theirs.id, user)
    assert saved_rows(theirs.id)[0] == 1 and path.is_file()

    assert delete_document(mine.id, user)
    assert saved_rows(theirs.id)[1] > 0 and document_file(theirs.id, other_user) == path
    assert delete_document(theirs.id, other_user) and not path.exists()


@needs_db
def test_two_users_deleting_a_shared_file_together_leave_no_file(models: Models, user: str, other_user: str) -> None:
    owners = (user, other_user)
    ids = [ingest_document(pdf(), "knee.pdf", MODEL, owner).document.id for owner in owners]
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(delete_document, ids, owners)) == [True, True]
    assert list(ingest.DOCS_DIR.iterdir()) == []


@needs_db
def test_a_file_that_cannot_be_removed_keeps_everything_and_a_second_try_works(
    models: Models, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = ingest_document(pdf(), "knee.pdf", MODEL, user)

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(str(self))

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", refuse)
        with pytest.raises(FileNotDeleted):
            delete_document(result.document.id, user)
    assert saved_rows(result.document.id) == (1, result.chunks) and ingest.final_path(file_hash(pdf())).is_file()
    assert delete_document(result.document.id, user) and list(ingest.DOCS_DIR.iterdir()) == []


@needs_db
def test_a_missing_file_does_not_stop_a_delete(models: Models, user: str) -> None:
    saved = ingest_document(pdf(), "knee.pdf", MODEL, user).document
    ingest.final_path(file_hash(pdf())).unlink()
    assert delete_document(saved.id, user) and saved_rows(saved.id) == (0, 0)


@needs_db
def test_an_upload_that_found_the_document_before_its_delete_saves_it_again(
    models: Models, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lookup says "already saved", then the delete finishes: the file must not come back without a document."""
    first = ingest_document(pdf(), "knee.pdf", MODEL, user)
    monkeypatch.setattr(ingest, "saved_document", lambda sha, embed_model, user_id: (first.document, first.chunks))
    assert delete_document(first.document.id, user)
    again = ingest_document(pdf(), "knee.pdf", MODEL, user)
    assert again.created and saved_rows(again.document.id) == (1, again.chunks) and ingest.final_path(file_hash(pdf())).is_file()


@needs_db
def test_a_delete_between_the_commit_and_the_rename_leaves_no_file(models: Models, user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    real = ingest.still_saved

    def deleted_first(document_id: int, sha: str, user_id: str) -> Any:
        assert delete_document(document_id, user_id)
        return real(document_id, sha, user_id)

    monkeypatch.setattr(ingest, "still_saved", deleted_first)
    ingest_document(pdf(), "knee.pdf", MODEL, user)
    assert list_documents(user) == [] and list(ingest.DOCS_DIR.iterdir()) == []

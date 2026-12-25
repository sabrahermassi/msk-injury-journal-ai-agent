"""Project 4.2, Medical PDFs: save a document, list it, fix its fields, find its file, delete it.

`ingest_document` is the upload, step by step, from docs/redesign/pdf-ingestion-spec.md ("The upload, step by step"): the
cheap checks, the same-hash check, the text check and layout (in a child process), the chunks, the 8 fields, the vectors, then one
transaction for the document and its chunks, and the file renamed to its final name after the commit. Running it twice on the same
file changes nothing. Nothing is half saved: every refusal leaves the database and data/docs/ as they were.

The file's name and text are never logged or put in an error: logs hold ids and counts only. The original file name is stored as
text (the title) and never used as a path; the path is always built from the hash.
"""

import hashlib
import logging
import os
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Literal

import psycopg
from pydantic import BaseModel

from app.ask_notes.pdf_check import PdfRefused, check_bytes, check_pdf_isolated
from app.ask_notes.pdf_chunker import chunk_pdf
from app.ask_notes.pdf_fields import DocumentFields, FieldsFailed, fields_of
from app.ask_notes.pdf_prefix import texts_to_embed
from app.core import audit
from app.core.cards import forget_card_questions
from app.core.db import connect
from app.core.embed import embed_documents
from app.core.model_call import ModelUnavailableError

logger = logging.getLogger(__name__)

ROOT = Path(__file__).parents[2]
DOCS_DIR = ROOT / "data" / "docs"  # git-ignored; written here, never listed or read by the code that checks or logs
EMBED_BATCH = 32  # chunks sent to the embedding model in one call
LEFTOVER_AGE_S = 3600  # an upload takes minutes at most, so a .tmp file this old belongs to a process that died
TITLE_MAX = 200  # the stored title (the original file name) is cut here
NO_TITLE = "document.pdf"

DocType = Literal["report", "letter", "lab_result"]


class Document(BaseModel):
    """What the upload, the list and the fix return: one shape. The patient's name is never in it."""

    id: int
    title: str
    page_count: int
    doc_date: date | None
    doctor: str | None
    clinic: str | None
    diagnosis: str | None
    medications: str | None
    follow_ups: str | None
    body_part: str | None
    doc_type: DocType | None


class UploadResult(BaseModel):
    document: Document
    created: bool  # False: its document was already there (a new EMBED_MODEL still adds chunks)
    chunks: int
    blank_pages: list[int] = []  # page numbers (from 1) with no text: not searchable


class DocumentFieldValues(BaseModel):
    """The 8 fields as they are saved: the fix route's body, once validated."""

    doc_date: date | None
    doctor: str | None
    clinic: str | None
    diagnosis: str | None
    medications: str | None
    follow_ups: str | None
    body_part: str | None
    doc_type: DocType | None


COLUMNS = (
    "d.id, d.original_name, d.page_count, d.doc_date, d.doctor, d.clinic, d.diagnosis, d.medications, d.follow_ups,"
    " d.body_part, d.doc_type"
)


def to_document(row: tuple[object, ...]) -> Document:
    return Document.model_validate(dict(zip(Document.model_fields, row, strict=True)))


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def final_path(sha: str) -> Path:
    return DOCS_DIR / f"{sha}.pdf"


def stored_path(sha: str) -> str:
    return f"data/docs/{sha}.pdf"  # relative to the project folder, as `documents.file_path` says


def clean_title(name: str | None) -> str:
    """The upload's file name as the title: no NUL (Postgres can't hold it), no path part, cut to TITLE_MAX. Text only."""
    title = (name or "").replace("\x00", "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return title[:TITLE_MAX] or NO_TITLE


def saved_document(sha: str, embed_model: str, user_id: str) -> tuple[Document, int] | None:
    """The document with this hash and how many chunks it has for this embedding model, or None."""
    with connect(read_limits=True) as conn:
        row = conn.execute(
            f"SELECT {COLUMNS}, (SELECT count(*) FROM chunks c WHERE c.document_id = d.id AND c.embed_model = %s)"
            " FROM documents d WHERE d.user_id = %s AND d.file_hash = %s",
            (embed_model, user_id, sha),
        ).fetchone()
    if row is None:
        return None
    return to_document(row[:-1]), int(row[-1])


def write_file(path: Path, data: bytes) -> None:
    """Write `data` to `path` through a private temporary name, then rename: a rename is atomic, so a reader never sees half a file."""
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.stem}.{secrets.token_hex(8)}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        discard(temporary)


def discard(path: Path) -> None:
    """Remove this upload's own temporary file. A failure here must not hide the real error, so it is only logged."""
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        logger.warning("temporary file not removed: %s", type(error).__name__)


def remove_leftover_temporary_files(now: float | None = None) -> None:
    """At startup: a process that died between writing and renaming leaves a .tmp file. Only files older than
    LEFTOVER_AGE_S go, so a second process starting never deletes a temporary file of an upload that is still running."""
    if DOCS_DIR.is_dir():
        cutoff = (time.time() if now is None else now) - LEFTOVER_AGE_S
        for leftover in DOCS_DIR.glob("*.tmp"):
            try:
                old = leftover.stat().st_mtime < cutoff
            except FileNotFoundError:  # another process starting at the same time already removed it
                continue
            if old:
                discard(leftover)


def lock_file(conn: psycopg.Connection, sha: str) -> None:
    """Until the transaction ends, only this one may write or remove the file with this hash."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (sha,))


@contextmanager
def still_saved(document_id: int, sha: str, user_id: str) -> Iterator[bool]:
    """Holds the file's lock, and says if the document is still there: a file written for a document deleted meanwhile would
    stay on disk with no row."""
    with connect() as conn:
        lock_file(conn, sha)
        yield conn.execute("SELECT 1 FROM documents WHERE id = %s AND user_id = %s", (document_id, user_id)).fetchone() is not None


def restore_file(document_id: int, sha: str, data: bytes, user_id: str) -> bool:
    """Write a saved document's file again if it is missing. False if the document was deleted meanwhile."""
    path = final_path(sha)
    if path.exists():
        return True
    with still_saved(document_id, sha, user_id) as saved:
        if saved and not path.exists():
            write_file(path, data)
        return saved


def refuse_for(error: Exception) -> PdfRefused:
    """The spec's refusal for a failure in the model steps: fields_failed or model_down."""
    return PdfRefused("fields_failed" if isinstance(error, FieldsFailed) else "model_down")


def read_and_embed(data: bytes, embed_model: str) -> tuple[int, list[int], DocumentFields, list[tuple[int, str | None, str, list[float]]]]:
    """The slow part, outside any transaction: the text check, the chunks, the 8 fields, the vectors.
    Returns the page count, the pages with no text, the fields and (page, section title, text, vector) per chunk, in order."""
    text = check_pdf_isolated(data)
    chunks = chunk_pdf(text.layout)
    if not chunks:
        raise PdfRefused("unreadable")  # text, but no passage Ask could ever use: saving it would be a success that does nothing
    try:
        fields = fields_of(chunks)
        vectors: list[list[float]] = []
        to_embed = texts_to_embed(fields, chunks)
        for start in range(0, len(to_embed), EMBED_BATCH):
            vectors += embed_documents(to_embed[start : start + EMBED_BATCH], embed_model)
    except (FieldsFailed, ModelUnavailableError) as error:
        logger.warning("document not read: %s", type(error).__name__)
        raise refuse_for(error) from error
    return len(text.pages), text.blank_pages, fields, [(c.page, c.section_title, c.text, v) for c, v in zip(chunks, vectors, strict=True)]


def ingest_document(data: bytes, original_name: str | None, embed_model: str, user_id: str) -> UploadResult:
    """The upload. Raises PdfRefused (a refusal from the spec's table); returns the document and whether it is new."""
    check_bytes(data)  # empty, not a PDF, over 10 MB: no parser, no database
    sha = file_hash(data)
    path = final_path(sha)

    try:
        already = saved_document(sha, embed_model, user_id)
    except psycopg.Error as error:
        logger.error("document lookup failed: %s", type(error).__name__)
        raise PdfRefused("save_failed") from error
    try:  # the file is missing after a crash between the commit and the rename
        complete = already is not None and already[1] > 0 and restore_file(already[0].id, sha, data, user_id)
    except (psycopg.Error, OSError) as error:
        logger.error("document file not written: %s", type(error).__name__)
        raise PdfRefused("save_failed") from error
    if already is not None and complete:  # only the text check runs again: no model, nothing new saved
        document, saved_chunks = already
        # Blank pages are not saved, so they are found again: the first upload's answer, with its warning, may never have arrived.
        # If this check fails, the document is still saved, so the answer is the document without the list.
        try:
            blank_pages = check_pdf_isolated(data).blank_pages
        except PdfRefused as error:
            logger.warning("blank pages of a saved document not checked: %s", error.code)
            blank_pages = []
        return UploadResult(document=document, created=False, chunks=saved_chunks, blank_pages=blank_pages)

    page_count, blank_pages, fields, chunks = read_and_embed(data, embed_model)

    temporary = path.with_name(f"{sha}.{secrets.token_hex(8)}.tmp")
    try:
        DOCS_DIR.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(data)
        with connect() as conn:
            row = conn.execute(
                "INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count, doc_date, doctor, clinic,"
                " diagnosis, medications, follow_ups, body_part, doc_type)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (user_id, file_hash) DO NOTHING RETURNING id",
                (user_id, sha, stored_path(sha), clean_title(original_name), page_count,
                 date.fromisoformat(fields.doc_date) if fields.doc_date else None, fields.doctor, fields.clinic,
                 fields.diagnosis, fields.medications, fields.follow_ups, fields.body_part, fields.doc_type),
            ).fetchone()
            created = row is not None  # None: another upload of the same file committed first
            found = row or conn.execute(
                "SELECT id FROM documents WHERE user_id = %s AND file_hash = %s", (user_id, sha)
            ).fetchone()
            assert found is not None
            document_id = int(found[0])
            if created:
                audit.record(conn, "pdf_saved", user_id, document_id)
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO chunks (document_id, position, text, embedding, embed_model, page, section_title)"
                    " VALUES (%s, %s, %s, %s::vector, %s, %s, %s)"
                    " ON CONFLICT (document_id, position, embed_model) DO NOTHING",
                    [(document_id, position, text, str(vector), embed_model, page, title)
                     for position, (page, title, text, vector) in enumerate(chunks)],
                )
            saved = conn.execute(f"SELECT {COLUMNS} FROM documents d WHERE d.id = %s AND d.user_id = %s", (document_id, user_id)).fetchone()
            assert saved is not None
            document = to_document(saved)
    except (psycopg.Error, OSError) as error:  # before the commit: nothing was saved
        discard(temporary)  # only this upload's own temporary name
        logger.error("document not saved: %s", type(error).__name__)
        raise PdfRefused("save_failed") from error
    try:
        with still_saved(document_id, sha, user_id) as saved_now:
            if saved_now and (created or not path.exists()):
                os.replace(temporary, path)  # after the commit: a failed upload never touches a saved document's file
    except (psycopg.Error, OSError) as error:
        # The document is saved and searchable; only its file is missing. The next upload of the same file writes it again
        # (the spec's "process dies between the commit and the rename"), so this is not a refusal.
        logger.error("document %s saved, file not renamed: %s", document_id, type(error).__name__)
    finally:
        discard(temporary)
    logger.info("document %s saved with %s chunks (created: %s)", document_id, len(chunks), created)
    return UploadResult(document=document, created=created, chunks=len(chunks), blank_pages=blank_pages)


def list_documents(user_id: str) -> list[Document]:
    """This user's documents: newest date first, no date last, then the newest upload. At most about 50, so no paging."""
    with connect(read_limits=True) as conn:
        rows = conn.execute(
            f"SELECT {COLUMNS} FROM documents d WHERE d.user_id = %s ORDER BY d.doc_date DESC NULLS LAST, d.created_at DESC, d.id DESC",
            (user_id,),
        ).fetchall()
    return [to_document(row) for row in rows]


def get_document(document_id: int, user_id: str) -> Document | None:
    """One of this user's documents, or None."""
    with connect(read_limits=True) as conn:
        row = conn.execute(f"SELECT {COLUMNS} FROM documents d WHERE d.id = %s AND d.user_id = %s", (document_id, user_id)).fetchone()
    return to_document(row) if row else None


def fix_document_fields(document_id: int, fields: DocumentFieldValues, user_id: str) -> Document | None:
    """Replace the 8 fields of one document. Only these change: the hash, the file, the chunks and the vectors stay."""
    with connect() as conn:
        audit.lock_user(conn, user_id)
        row = conn.execute(
            "UPDATE documents d SET doc_date = %s, doctor = %s, clinic = %s, diagnosis = %s, medications = %s, follow_ups = %s,"
            " body_part = %s, doc_type = %s WHERE d.id = %s AND d.user_id = %s RETURNING " + COLUMNS,
            (fields.doc_date, fields.doctor, fields.clinic, fields.diagnosis, fields.medications, fields.follow_ups,
             fields.body_part, fields.doc_type, document_id, user_id),
        ).fetchone()
        if row:
            audit.record(conn, "fields_corrected", user_id, document_id, "pdf")
    return to_document(row) if row else None


class FileNotDeleted(Exception):
    """The PDF's file could not be removed, so nothing was deleted."""


def delete_document(document_id: int, user_id: str) -> bool:
    """Delete one of this user's documents, its chunks (ON DELETE CASCADE) and its file. False if it isn't theirs.

    The file goes before the commit: if it can't be removed, the row comes back (FileNotDeleted), so no PDF stays on disk
    without a row. If the commit fails after that, deleting again works, because a missing file is not an error."""
    with connect() as conn:
        audit.lock_user(conn, user_id)
        row = conn.execute("DELETE FROM documents WHERE id = %s AND user_id = %s RETURNING file_hash", (document_id, user_id)).fetchone()
        if row is None:
            return False
        forget_card_questions(conn, user_id)
        audit.record(conn, "pdf_deleted", user_id, document_id)
        sha = str(row[0])
        lock_file(conn, sha)  # else two users deleting it together would each see the other's row, and both keep the file
        # Every user on purpose: the file is shared by all documents with this hash. Only whether one exists is read.
        shared = conn.execute("SELECT 1 FROM documents WHERE file_hash = %s LIMIT 1", (sha,)).fetchone()
        if shared is None:
            try:
                final_path(sha).unlink(missing_ok=True)
            except OSError as error:
                logger.error("document %s not deleted, its file could not be removed: %s", document_id, type(error).__name__)
                raise FileNotDeleted from error
    logger.info("document %s deleted", document_id)
    return True


def document_file(document_id: int, user_id: str) -> Path | None | Literal["missing"]:
    """The saved PDF of this user's document: its path, "missing" when the row exists but the file does not, None when no such
    document. The path is built from the row's hash, never from anything the client sent."""
    with connect(read_limits=True) as conn:
        row = conn.execute("SELECT file_hash FROM documents WHERE id = %s AND user_id = %s", (document_id, user_id)).fetchone()
    if row is None:
        return None
    path = final_path(str(row[0]))
    if not path.is_file():
        return "missing"
    with connect(with_vectors=False) as conn:  # a PDF whose opening can't be recorded is not opened
        audit.record(conn, "pdf_opened", user_id, document_id)
    return path

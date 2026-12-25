"""Project 4.2, Medical PDFs: the document routes.

POST /documents                      the upload: check, read, extract the fields, chunk, embed, save (ingest_document.py)
GET  /documents                      this user's documents with their 8 fields
PUT  /documents/{id}/fields          correct the 8 fields (all required, null = unknown)
GET  /documents/{id}/file            the saved PDF, to open at a cited page
DELETE /documents/{id}               delete it for good, with its chunks and its file

The bodies are in docs/redesign/api-reference.md. The file's name and text are never logged or put in an error.
"""

from datetime import date
from functools import partial
from typing import Annotated, Literal

import anyio
import anyio.to_thread
from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.datastructures import UploadFile

from app.ask_notes.ingest_document import (
    Document,
    DocumentFieldValues,
    FileNotDeleted,
    UploadResult,
    delete_document,
    document_file,
    fix_document_fields,
    get_document,
    ingest_document,
    list_documents,
)
from app.ask_notes.pdf_check import MAX_BYTES, MAX_CHILDREN, REFUSALS, PdfRefused
from app.ask_notes.router import reject_nul
from app.core.auth_router import CurrentUser
from app.core.env import require_env
from app.core.request_limits import StrictRequest

router = APIRouter(tags=["documents"])

# The body is the file plus the multipart envelope (boundaries and headers), so its limit is a little over 10 MB.
# A body over it is refused before it is read, with the same coded refusal as a file over 10 MB.
UPLOAD_BODY_BYTES = MAX_BYTES + 100_000
UPLOAD_LIMIT = (UPLOAD_BODY_BYTES, {"code": "too_large", "message": REFUSALS["too_large"][1]})


# At most MAX_CHILDREN PDFs are read at once; the others wait here, in the event loop. A wait inside the server's shared
# thread pool would use up its threads (40) and stop other routes, such as the agent's, from starting their own work.
PDF_READS = anyio.CapacityLimiter(MAX_CHILDREN)



NAME_MAX = 200  # doctor, clinic, body part
LONG_MAX = 2_000  # diagnosis, medications, follow-ups: the longest answer written by hand for the fake PDFs is about 500
# The limit is for a value that changes. Extraction keeps a long value the PDF holds, and a saved one may stay on an edit.
FIELD_LIMITS = {"doctor": NAME_MAX, "clinic": NAME_MAX, "body_part": NAME_MAX, "diagnosis": LONG_MAX, "medications": LONG_MAX, "follow_ups": LONG_MAX}


class DocumentFieldsRequest(StrictRequest):
    """The corrected fields. All 8 are required (a missing one would clear it); null means the PDF does not say."""

    doc_date: date | None
    # No length limit here: a value saved before the limit existed must not block an edit of another field. The route checks the
    # limit (NAME_MAX, LONG_MAX below) on a value that changes. The body is capped as a whole (1 MB).
    doctor: str | None
    clinic: str | None
    diagnosis: str | None
    medications: str | None
    follow_ups: str | None
    body_part: str | None
    doc_type: Literal["report", "letter", "lab_result"] | None

    @field_validator("doctor", "clinic", "diagnosis", "medications", "follow_ups", "body_part")
    @classmethod
    def clean(cls, text: str | None) -> str | None:
        if text is None:
            return None
        reject_nul(text)
        return text.strip() or None  # only spaces = unknown


class DocumentList(BaseModel):
    documents: list[Document]


DocumentId = Annotated[int, Path(ge=1)]


def refusal(code: str) -> HTTPException:
    """The refusal in the spec's shape: {"detail": {"code": ..., "message": ...}}, with the code's status."""
    status, message = REFUSALS[code]
    return HTTPException(status_code=status, detail={"code": code, "message": message})


async def read_one_file(request: Request) -> tuple[str | None, bytes]:
    """The name and the bytes of the one file in the field `file`. No file, a second file or any other field is refused."""
    try:
        form = await request.form(max_files=10, max_fields=10)
    except StarletteHTTPException as error:  # the form reader raises Starlette's base class; FastAPI's is a subclass
        if error.status_code == 413:  # BodySizeLimit stopped a body sent in chunks: keep its coded refusal
            raise
        raise refusal("bad_upload") from error  # the form reader can't read the body, or it has too many parts
    try:
        parts = form.multi_items()
        if len(parts) != 1 or parts[0][0] != "file" or not isinstance(parts[0][1], UploadFile):
            raise refusal("bad_upload")
        return parts[0][1].filename, await parts[0][1].read()
    finally:
        await form.close()


@router.post("/documents")
async def upload_document(request: Request, user: CurrentUser) -> UploadResult:
    name, data = await read_one_file(request)
    embed_model = require_env("EMBED_MODEL")
    try:
        # the whole pipeline waits for a child process and for the model: not on the event loop
        return await anyio.to_thread.run_sync(partial(ingest_document, data, name, embed_model, user.id), limiter=PDF_READS)
    except PdfRefused as error:
        raise refusal(error.code) from error


@router.get("/documents")
def list_documents_endpoint(user: CurrentUser) -> DocumentList:
    return DocumentList(documents=list_documents(user.id))


@router.put("/documents/{document_id}/fields")
def fix_fields_endpoint(document_id: DocumentId, request: DocumentFieldsRequest, user: CurrentUser) -> Document:
    """Correct a document's 8 fields. Only these change. 404 if it isn't yours. A value longer than its limit is refused
    unless it is the value already saved (an unrelated edit must still work); the answer is 422 with the code `too_long`."""
    values = DocumentFieldValues(**request.model_dump())
    stored = get_document(document_id, user.id)
    if stored is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    for name, limit in FIELD_LIMITS.items():
        new = getattr(values, name)
        if new is not None and len(new) > limit and new != getattr(stored, name):
            raise HTTPException(status_code=422, detail={"code": "too_long", "message": f"The {name.replace('_', ' ')} is longer than {limit} characters. Shorten it."})
    document = fix_document_fields(document_id, values, user.id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    return document


@router.delete("/documents/{document_id}", status_code=204)
def delete_document_endpoint(document_id: DocumentId, request: Request, user: CurrentUser) -> None:
    """Delete a document for good. 404 if it isn't yours; 503 if its file can't be removed, and then nothing is deleted."""
    try:
        deleted = delete_document(document_id, user.id)
    except FileNotDeleted as error:
        raise HTTPException(status_code=503, detail="This PDF was not deleted, because its file could not be removed. Try again.") from error
    if not deleted:
        raise HTTPException(status_code=404, detail="Document not found.")
    request.app.state.forget_chats(user.id)


@router.get("/documents/{document_id}/file")
def file_endpoint(document_id: DocumentId, user: CurrentUser) -> FileResponse:
    """The saved PDF, served only as application/pdf. The path comes from the row's hash, never from the request."""
    found = document_file(document_id, user.id)
    if found is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    if found == "missing":
        raise HTTPException(status_code=404, detail="The file is missing. Upload it again.")
    return FileResponse(found, media_type="application/pdf", filename=f"document-{document_id}.pdf",
                        content_disposition_type="inline", headers={"X-Content-Type-Options": "nosniff"})

"""The text check for an uploaded PDF: the cheap checks that run before any model.

Order, cheapest first: empty, type (by content), size, can it be opened, page count, then the text layer.
A scan has no text layer, so it is refused: there is no OCR. Every refusal has the status, code and message
written in docs/redesign/pdf-ingestion-spec.md ("Refusals"). Nothing here logs or returns the file's name or text
in an error: the message is fixed text.
"""

import io
import logging
import multiprocessing
from dataclasses import dataclass
from multiprocessing.connection import Connection

import pdfplumber

from app.ask_notes.pdf_layout import Item, read_page

logger = logging.getLogger(__name__)
# On a damaged file, pdfminer logs warnings that print pieces of the file's content. Notes and PDFs are health
# data and the logs hold ids and numbers only, so only errors are kept.
for noisy in ("pdfminer", "pdfplumber"):
    logging.getLogger(noisy).setLevel(logging.ERROR)

MAX_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_PAGES = 50
# The scan rule. Starting guess from the spec, kept after trying it on the 15 fake PDFs: the real text PDFs have at
# least 320 characters in total (264 per page for the partly scanned one), the scan has 0, so nothing sits near the line.
MIN_TOTAL_CHARS = 200
MIN_CHARS_PER_PAGE = 25

# The slowest of the 15 fake PDFs (39 pages) takes 0.6 s. About 8 times that lets a slow real report pass, and stops a file
# built to keep the parser busy before it can use gigabytes of memory.
CHECK_SECONDS = 5.0
# 2 is enough for one user on a laptop, and each child can use gigabytes for up to CHECK_SECONDS.
# documents_router.py enforces it: the wait must come before a thread of the server's shared pool is taken.
MAX_CHILDREN = 2

# code: (status, message). The same table as "Refusals" in the spec; the model and disk refusals are made by ingest_document.py.
REFUSALS: dict[str, tuple[int, str]] = {
    "not_pdf": (415, "This file is not a PDF. Upload a PDF."),
    "too_large": (413, "This PDF is larger than 10 MB."),
    "too_many_pages": (422, "This PDF has more than 50 pages."),
    "no_text": (422, "This PDF has no readable text (it's a scan). Upload a PDF with selectable text."),
    "empty": (422, "This file is empty."),
    "unreadable": (422, "This PDF can't be read. It may be damaged, locked or too complex. Try saving it again."),
    "bad_upload": (400, "Upload exactly one PDF file."),  # no file, or more than one: made by the upload route
    "fields_failed": (503, "The model could not read the fields of this PDF. Nothing was saved. Try again."),
    "model_down": (503, "The model is not responding. Check that Ollama is running, then try again."),
    "save_failed": (500, "Saving failed. Nothing was saved. Try again."),
}


class PdfRefused(Exception):
    """The upload is refused. `status`, `code` and `message` go to the user; nothing else does."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.status, self.message = REFUSALS[code]
        super().__init__(self.message)


@dataclass(frozen=True)
class PdfText:
    pages: list[str]  # the text of each page, in order; "" for a page with no text layer
    blank_pages: list[int]  # page numbers (from 1) with no text: not searchable, and the user is told
    layout: list[Item]  # the lines (font, position) and tables of every page, in reading order: the chunker's input


def looks_like_scan(pages: list[str]) -> bool:
    """True when the whole file has almost no text: under 200 characters in total, or under 25 per page on average."""
    total = sum(len(page.strip()) for page in pages)
    return total < MIN_TOTAL_CHARS or total / len(pages) < MIN_CHARS_PER_PAGE


def check_bytes(data: bytes) -> None:
    """The checks that need no parser: empty, type by content, size. Raises PdfRefused."""
    if not data:
        raise PdfRefused("empty")
    if not data.startswith(b"%PDF-"):  # by content, not by the file name or the type the browser sends
        raise PdfRefused("not_pdf")
    if len(data) > MAX_BYTES:
        raise PdfRefused("too_large")


def check_pdf(data: bytes) -> PdfText:
    """Check an uploaded file and read its text layer. Returns the text, or raises PdfRefused."""
    check_bytes(data)
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:  # before reading any text
                raise PdfRefused("too_many_pages")
            pages = [(page.extract_text() or "").strip() for page in pdf.pages]
            if pages and looks_like_scan(pages):  # a scan is refused before any layout work is spent on it
                raise PdfRefused("no_text")
            layout = [item for number, page in enumerate(pdf.pages, start=1) for item in read_page(page, number)]
    except PdfRefused:  # our own refusal from inside the block: not a damaged file
        raise
    except Exception as error:
        # A damaged or locked file fails in the parser in many ways. Keep only library calls in this try, or our own bugs read as
        # "can't be read". Only the class name is logged: the message can hold file content.
        logger.warning("PDF could not be read: %s", type(error).__name__)
        raise PdfRefused("unreadable") from error
    if not pages:  # a PDF with no pages has no text either
        raise PdfRefused("unreadable")
    return PdfText(pages=pages, blank_pages=[number for number, text in enumerate(pages, start=1) if not text], layout=layout)


def run_check_in_child(connection: Connection, data: bytes) -> None:
    """The child process: run the check and send back the text, or the refusal's code. Nothing else leaves it."""
    try:
        connection.send(("text", check_pdf(data)))
    except PdfRefused as error:
        connection.send(("refused", error.code))
    finally:
        connection.close()


def check_pdf_isolated(data: bytes, seconds: float = CHECK_SECONDS) -> PdfText:
    """check_pdf in a short-lived child process that is killed when it runs over `seconds`.

    The size and page caps count the compressed file, not the work the parser does: a few KB of repeated drawing
    commands can take minutes and gigabytes. In a child, such a file costs the child, not the API. A child that is
    killed, or that dies, is `unreadable`, the same refusal as a damaged file. "spawn" starts a clean process: forking
    a server that has threads can copy a held lock into the child.
    """
    check_bytes(data)  # a file refused for its bytes alone costs no process
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    child = context.Process(target=run_check_in_child, args=(sender, data), daemon=True)
    child.start()
    sender.close()  # only the child holds the sending end, so a child that dies ends the wait at once
    try:
        if not receiver.poll(seconds):
            logger.warning("PDF check stopped after %.1f s", seconds)
            raise PdfRefused("unreadable")
        try:
            kind, value = receiver.recv()
        except (EOFError, OSError) as error:  # the child died before it answered, or half way through (it ran out of memory)
            logger.warning("PDF check ended without an answer")
            raise PdfRefused("unreadable") from error
    finally:
        if child.is_alive():
            child.kill()
        child.join()
        receiver.close()
    if kind == "refused":
        raise PdfRefused(value)
    assert isinstance(value, PdfText)
    return value

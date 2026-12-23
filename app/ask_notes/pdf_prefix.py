"""The header put in front of a PDF chunk before it is embedded: "Report 2024-03-12 | Dr. X | Findings".

It gives a short chunk (one diagnosis sentence) the context it lacks. It is used for the vector only: the chunk's saved text
never holds it, so it can never appear in a quote. It is built from the document's fields and the chunk's section title, so it
never holds the patient's name (the fields have none).
"""

from app.ask_notes.pdf_chunker import PdfChunk
from app.ask_notes.pdf_fields import PATIENT_LABEL, DocumentFields, looks_like_a_name

TYPE_WORDS = {"report": "Report", "letter": "Letter", "lab_result": "Lab result"}


def names_the_patient(title: str) -> bool:
    """A heading that a label points at a name in ("Patient: Alex Sample"): the same rule as the text the field reader sees."""
    return any(looks_like_a_name(match[1]) for match in PATIENT_LABEL.finditer(title))


def search_header(fields: DocumentFields, section_title: str | None, with_body_part: bool = False) -> str:
    """The header line, or "" when there is nothing to say. A null part is left out, so there is never an empty slot."""
    kind = TYPE_WORDS.get(fields.doc_type or "")
    first = " ".join(part for part in (kind, fields.doc_date) if part)  # "Report 2024-03-12", "Report" or "2024-03-12"
    body_part = fields.body_part if with_body_part else None
    # a heading can hold the name, the fields cannot
    title = None if section_title and names_the_patient(section_title) else section_title
    return " | ".join(part for part in (first, fields.doctor, body_part, title) if part)


def texts_to_embed(fields: DocumentFields, chunks: list[PdfChunk], with_body_part: bool = False) -> list[str]:
    """The text of each chunk with its header on a line above, in the order of `chunks`. The chunks are not changed."""
    texts = []
    for chunk in chunks:
        header = search_header(fields, chunk.section_title, with_body_part)
        texts.append(f"{header}\n{chunk.text}" if header else chunk.text)
    return texts

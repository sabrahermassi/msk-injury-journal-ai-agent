"""Cut a PDF's layout (pdf_layout.py) into chunks: one per section, split only when too long, each with its page.

The rules are in docs/redesign/pdf-ingestion-spec.md, "Chunking". In short:
- A heading is a short line in bold or in a larger font. A numbered line (`1. History`) or a line in capitals also counts,
  when it stands alone on its own lines. The text between two headings is one section.
- A section is split only when it is longer than MAX_CHARS, at a paragraph end first, then at a sentence end. One
  sentence longer than MAX_CHARS is the exception: it is cut at the last space that fits, because a piece must fit the
  limit. A point followed at once by a digit (`8.2`, `.5`) is never a sentence end, and a number is never cut.
- A table row (or header) longer than MAX_CHARS stays whole in its own piece, with the header: a cut row would lose its
  column titles.
- A table is its own chunk, with its header row. Two ways to keep it: "whole" (one chunk) or "rows" (parent-child: one
  small chunk per row with the header repeated, and the whole table as the parent for the answer).
- The text saved is cleaned: line breaks inside a paragraph become spaces, a word broken by a hyphen at the end of a
  line is joined, runs of spaces become one. The quote check later compares with this text.
- Running headers, footers and page numbers are dropped.

This file reads no PDF and calls no model: it takes the layout and returns chunks, so every rule is a plain test.
"""

import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from app.ask_notes.chunker import sentence_spans
from app.ask_notes.pdf_layout import Item, Line, Table

# Measured with nomic-embed-text (docs/redesign/pdf-ingestion-spec.md): 1600 characters (about 330 tokens) with no overlap tied
# for the best hit@5 and MRR@5, and shows less text than the 2400 settings it tied with.
MAX_CHARS = 1600
OVERLAP = 0.0  # a share of MAX_CHARS repeated at the start of the next chunk: 10% and 20% did not help

PARAGRAPH_GAP = 0.8  # a gap between two lines of more than this many font sizes starts a new paragraph
TITLE_FACTOR = 1.4  # a line this much larger than the body text is the document's title, not a section heading
MAX_HEADING_CHARS = 80
NUMBERED = re.compile(r"^\d+(\.\d+)*\.?\s+\S")  # 1. History, 2.1 Plan
PAGE_NUMBER = re.compile(r"^(page\s+)?\d+(\s+(of|/)\s+\d+)?$", re.IGNORECASE)
PAGE_COUNTER = re.compile(r"\bpage\s+\d+(\s+(of|/)\s+\d+)?$", re.IGNORECASE)  # "... Page 1 of 1" ends a footer
ENDS_A_SENTENCE = (".", "!", "?", ":")

TableMode = Literal["whole", "rows"]


@dataclass(frozen=True)
class PdfChunk:
    position: int  # 0, 1, 2 ... in document order
    page: int  # the first page the chunk's text is on
    section_title: str | None  # None before the first heading, and in a letter with no headings
    kind: Literal["text", "table", "table_row"]
    text: str
    # A table_row chunk points at its whole table (kind "table"), which is shown to the model instead of the row.
    # In "rows" mode the table chunk itself is not searched: only its rows are.
    parent_position: int | None = None


def is_page_noise(line: Line, pages_with_text: Counter[str]) -> bool:
    """A running header, footer or page number: in the page margin and repeated on other pages, a bare number, or a
    line that ends in a page counter.

    A line that appears once is kept, however small: a footnote or small print can hold a real finding.
    """
    if not line.in_margin:
        return False
    return pages_with_text[repeat_key(line.text)] > 1 or bool(PAGE_NUMBER.match(line.text) or PAGE_COUNTER.search(line.text))


def repeat_key(text: str) -> str:
    return re.sub(r"\d+", "#", text.lower())  # "Page 2 of 39" and "Page 3 of 39" are the same running footer


def starts_new_paragraph(previous: Line, line: Line) -> bool:
    """The gap between two lines is bigger than a line break, or the second line is higher up (the next column)."""
    return line.top < previous.top or line.page != previous.page or line.top - previous.bottom > PARAGRAPH_GAP * line.size


def is_heading(line: Line, before: Line | None, after: Line | None, body_size: float) -> bool:
    if len(line.text) > MAX_HEADING_CHARS or line.text.endswith(".") or line.size >= body_size * TITLE_FACTOR:
        return False
    by_font = line.bold or line.size > body_size + 0.5
    letters = [char for char in line.text if char.isalpha()]
    by_pattern = bool(NUMBERED.match(line.text)) or (len(letters) >= 3 and line.text == line.text.upper())
    on_its_own = (before is None or starts_new_paragraph(before, line)) and (after is None or starts_new_paragraph(line, after))
    return by_font or (by_pattern and on_its_own)


def join_with_starts(lines: list[str]) -> tuple[str, list[int]]:
    """One paragraph of text from its lines, and where each line starts in that text.

    A word broken by a hyphen at a line end is joined (the hyphen is dropped), the rest is joined by a space, and runs
    of spaces become one. The starts are measured on the text as it ends up, so they stay right after a hyphen is dropped.
    """
    text = ""
    starts: list[int] = []
    for raw in lines:
        line = " ".join(raw.split())
        if not text:
            starts.append(0)
            text = line
        elif text.endswith("-") and len(text) > 1 and text[-2].islower() and line[:1].islower():
            starts.append(len(text) - 1)  # satis- / factorily. A real compound broken exactly there loses its hyphen.
            text = text[:-1] + line
        else:
            starts.append(len(text) + 1)
            text = f"{text} {line}"
    return text, starts


@dataclass(frozen=True)
class Paragraph:
    text: str
    # (offset in text, page) where the page changes, ascending: a paragraph can go on over a page break
    page_starts: list[tuple[int, int]]

    @property
    def page(self) -> int:
        return self.page_starts[0][1]

    def page_at(self, offset: int) -> int:
        page = self.page_starts[0][1]
        for start, start_page in self.page_starts:
            if start > offset:
                break
            page = start_page
        return page


def paragraph_of(lines: list[Line]) -> Paragraph:
    text, line_starts = join_with_starts([line.text for line in lines])
    starts = [(0, lines[0].page)]
    for number in range(1, len(lines)):
        if lines[number].page != lines[number - 1].page:
            starts.append((line_starts[number], lines[number].page))
    return Paragraph(text, starts)


@dataclass
class Section:
    title: str | None
    # ("text", page, Paragraph) or ("table", page, Table), in reading order
    blocks: list[tuple[str, int, Paragraph | Table]]


def sections_of(layout: list[Item]) -> list[Section]:
    if not layout:
        return []
    lines = [item for item in layout if isinstance(item, Line)]
    body = Counter[float]()
    for line in lines:
        if not line.in_margin:
            body[line.size] += len(line.text)
    if not body:  # only margin lines, or only tables: no body font to compare with, so no heading by size
        for line in lines:
            body[line.size] += len(line.text)
    body_size = body.most_common(1)[0][0] if body else 0.0
    pages_with_text: Counter[str] = Counter()
    for key in {(line.page, repeat_key(line.text)) for line in lines if line.in_margin}:
        pages_with_text[key[1]] += 1
    kept = [item for item in layout if not (isinstance(item, Line) and is_page_noise(item, pages_with_text))]

    sections = [Section(None, [])]
    paragraph: list[Line] = []
    last_heading: Line | None = None  # the heading line just before this one, when a heading wraps onto a second line

    def end_paragraph() -> None:
        if paragraph:
            sections[-1].blocks.append(("text", paragraph[0].page, paragraph_of(paragraph)))
            paragraph.clear()

    text_lines = [item for item in kept if isinstance(item, Line)]
    index = {id(line): number for number, line in enumerate(text_lines)}
    for item in kept:
        if isinstance(item, Table):
            end_paragraph()
            last_heading = None
            sections[-1].blocks.append(("table", item.page, item))
            continue
        number = index[id(item)]
        before = text_lines[number - 1] if number > 0 else None
        after = text_lines[number + 1] if number + 1 < len(text_lines) else None
        if is_heading(item, before, after, body_size):
            end_paragraph()
            wraps = last_heading is not None and not sections[-1].blocks and not starts_new_paragraph(last_heading, item)
            if wraps and sections[-1].title:  # a long heading in a narrow column wraps: one title, not two sections
                sections[-1].title = f"{sections[-1].title} {item.text}"
            else:
                sections.append(Section(item.text, []))
            last_heading = item
            continue
        last_heading = None
        if paragraph and starts_new_paragraph(paragraph[-1], item):
            # A paragraph that goes on over a page break: no sentence end before it, and a small letter after it.
            previous = paragraph[-1]
            continues = item.page == previous.page + 1 and not previous.text.endswith(ENDS_A_SENTENCE) and item.text[:1].islower()
            if not continues:
                end_paragraph()
        paragraph.append(item)
    end_paragraph()
    return [section for section in sections if section.blocks]


def join_decimals(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sentence spans where the point of a number (`8.2`, `.5`) is not a sentence end: `8.` and `2 mg/L.` are one span again.

    A point followed at once by a digit, with no space, is part of a number, whatever stands before it.
    """
    joined: list[tuple[int, int]] = []
    for start, end in spans:
        if joined:
            previous_start, previous_end = joined[-1]
            decimal = previous_end == start and text[previous_end - 1] == "." and text[start].isdigit()
            if decimal:
                joined[-1] = (previous_start, end)
                continue
        joined.append((start, end))
    return joined


def cut_at_spaces(text: str, start: int, end: int, max_chars: int) -> list[tuple[int, int]]:
    """A span longer than max_chars cut at the last space that fits, so a word or a number is never cut.

    Only a word longer than max_chars on its own, with no space in it, is cut at max_chars (the last resort).
    """
    pieces = []
    while end - start > max_chars:
        space = text.rfind(" ", start + 1, start + max_chars + 1)
        cut = space if space > start else start + max_chars
        pieces.append((start, cut))
        start = cut + 1 if space > start else cut
    pieces.append((start, end))
    return pieces


@dataclass(frozen=True)
class Piece:
    """A slice of a paragraph: the whole paragraph when it fits, else one sentence of it (or a part of a long one)."""

    paragraph: Paragraph
    start: int
    end: int

    @property
    def text(self) -> str:
        return self.paragraph.text[self.start : self.end]

    @property
    def page(self) -> int:
        return self.paragraph.page_at(self.start)  # the page where the piece starts


def gap_before(previous: Piece, piece: Piece) -> str:
    """What joins two pieces in a chunk: the original space inside a paragraph, a line break between paragraphs."""
    if piece.paragraph is previous.paragraph:
        return previous.paragraph.text[previous.end : piece.start]
    return "\n"


def joined(pieces: list[Piece]) -> str:
    text = pieces[0].text
    for previous, piece in zip(pieces, pieces[1:], strict=False):
        text += gap_before(previous, piece) + piece.text
    return text


def sentences_of(piece: Piece) -> list[Piece]:
    """The sentences of a piece, as pieces. A decimal point is not a sentence end."""
    text = piece.text
    spans = join_decimals(text, sentence_spans(text, len(text)))
    return [Piece(piece.paragraph, piece.start + start, piece.start + end) for start, end in spans]


def pieces_of(paragraph: Paragraph, max_chars: int) -> list[Piece]:
    """A paragraph over max_chars is cut at sentence ends, and a sentence over max_chars at a space.

    Every piece is a slice of the paragraph, so its text is exactly what the PDF said.
    """
    text = paragraph.text
    if len(text) <= max_chars:
        return [Piece(paragraph, 0, len(text))]
    # sentence_spans cuts a long sentence at a fixed length, which can land inside a number: ask for no cut here
    return [
        Piece(paragraph, start, end)
        for sentence_start, sentence_end in join_decimals(text, sentence_spans(text, len(text)))
        for start, end in cut_at_spaces(text, sentence_start, sentence_end, max_chars)
    ]


def overlap_tail(chunk: list[Piece], following: Piece, max_chars: int, budget: int) -> list[Piece]:
    """The last whole sentences of a chunk that start the next one: at most `budget` characters, room left for `following`.

    A tail that leaves no room for `following` is never taken, so the whole chunk is never repeated either (it was full).
    None when even the last sentence is over the budget.
    """
    sentences = [sentence for piece in chunk for sentence in sentences_of(piece)]
    tail: list[Piece] = []
    for sentence in reversed(sentences):
        candidate = [sentence, *tail]
        if len(joined(candidate)) > budget:
            break
        if len(joined(candidate)) + len(gap_before(candidate[-1], following)) + len(following.text) > max_chars:
            break
        tail = candidate
    return tail


def pack_pieces(pieces: list[Piece], max_chars: int, budget: int) -> list[list[Piece]]:
    """Group pieces into chunks of at most max_chars. A new chunk starts with the overlap tail of the one before it."""
    chunks: list[list[Piece]] = []
    current: list[Piece] = []
    size = 0
    for piece in pieces:
        extra = len(piece.text) + (len(gap_before(current[-1], piece)) if current else 0)
        if current and size + extra > max_chars:
            chunks.append(current)
            current = overlap_tail(current, piece, max_chars, budget) if budget > 0 else []
            size = len(joined(current)) if current else 0
            extra = len(piece.text) + (len(gap_before(current[-1], piece)) if current else 0)
        current.append(piece)
        size += extra
    if current:
        chunks.append(current)
    return chunks


def row_text(row: list[str]) -> str:
    return " ".join(cell for cell in row if cell)  # as the PDF reads: "C-reactive protein 8.2 mg/L 0.0 - 5.0"


def table_pieces(table: Table, max_chars: int) -> list[str]:
    """The table as text, header row first. Longer than max_chars: split by rows, the header row repeated in each piece.

    A single row longer than max_chars is not cut: it stays whole in its own piece with the header (a cut row would lose
    its column titles), so that piece can be longer than max_chars.
    """
    header, *rows = [row_text(row) for row in table.rows]
    whole = "\n".join([header, *rows])
    if len(whole) <= max_chars or not rows:
        return [whole]
    pieces: list[str] = []
    current: list[str] = []
    for row in rows:
        if current and len("\n".join([header, *current, row])) > max_chars:
            pieces.append("\n".join([header, *current]))
            current = []
        current.append(row)
    pieces.append("\n".join([header, *current]))
    return pieces


def chunk_pdf(layout: list[Item], table_mode: TableMode = "whole", max_chars: int = MAX_CHARS, overlap: float = OVERLAP) -> list[PdfChunk]:
    """The chunks of a document, in order. Pages are numbered from 1.

    `overlap` is a share of max_chars: a text chunk that follows another in the same section starts with the last whole
    sentences of that one, up to that many characters. Tables and the first chunk of a section have none.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if not 0 <= overlap < 0.5:
        raise ValueError("overlap must be 0 or more and under 0.5 (half a chunk)")
    chunks: list[PdfChunk] = []

    def add(page: int, title: str | None, kind: Literal["text", "table", "table_row"], text: str, parent: int | None = None) -> int:
        chunks.append(PdfChunk(len(chunks), page, title, kind, text, parent))
        return len(chunks) - 1

    for section in sections_of(layout):
        paragraphs: list[Paragraph] = []

        def flush_text() -> None:
            pieces = [piece for paragraph in paragraphs for piece in pieces_of(paragraph, max_chars)]
            for chunk in pack_pieces(pieces, max_chars, int(overlap * max_chars)):
                add(chunk[0].page, section.title, "text", joined(chunk))
            paragraphs.clear()

        for kind, page, content in section.blocks:
            if kind == "text":
                assert isinstance(content, Paragraph)
                paragraphs.append(content)
                continue
            flush_text()
            assert isinstance(content, Table)
            if table_mode == "whole":
                for piece in table_pieces(content, max_chars):
                    add(page, section.title, "table", piece)
            else:
                header, *rows = [row_text(row) for row in content.rows]
                parent = add(page, section.title, "table", "\n".join([header, *rows]))
                for row in rows:
                    add(page, section.title, "table_row", f"{header}\n{row}", parent)
        flush_text()
    return chunks

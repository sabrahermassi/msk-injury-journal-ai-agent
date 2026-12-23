"""The two text splitters on random text: what must hold for any note and any PDF, because citations depend on it.

Every text comes from a fixed seed, so each run tests the same ones. A failure names its seed: `random_note(random.Random(seed))`
or `random_layout(random.Random(seed))` makes that text again.
"""

import random
from collections.abc import Iterator
from typing import get_args

import pytest

from app.ask_notes.chunker import chunk_note
from app.ask_notes.pdf_chunker import PdfChunk, TableMode, chunk_pdf
from app.ask_notes.pdf_layout import Item, Line, Table

NOTES = 5_000
LAYOUTS = 1_500
WORDS = ["knee", "pain", "8.2", ".5", "0.0", "-", "3", "x-ray", "e.g.", "Dr.", "genou\u0301", "\u00e9paule", "Stra\u00dfe", "\u819d\u304c\u75db\u3044",
         "\U0001f915", "\U0001f468\u200d\u2695\ufe0f", "50%", "satis-", "MRI", "?!", "...", "2024-03-12", "(left)", "\u201cok\u201d", "n\u00ba"]
SPACES = [" ", " ", " ", "  ", "\t", "\u00a0", "\u2003", "\u3000", "\u2028"]  # the last four: unusual spaces, all isspace()
LINE_BREAKS = ["\n", "\n\n", "\r\n"]


def random_text(rng: random.Random, words: int, spaces: list[str]) -> str:
    text = ""
    for _ in range(words):
        word = rng.choice(WORDS)
        if rng.random() < 0.05:
            word = rng.choice("ab\u00e97") * rng.randint(30, 120)  # longer than the smallest limits
        text += word + rng.choice(["", "", "", ".", "!", ","]) + rng.choice(spaces)
    return text


def random_note(rng: random.Random) -> str:
    return rng.choice(["", " ", "\n"]) + random_text(rng, rng.randint(0, 80), SPACES + LINE_BREAKS)


def test_a_note_loses_no_text_and_every_chunk_is_exactly_its_place_in_the_note() -> None:
    for seed in range(NOTES):
        rng = random.Random(seed)
        text = random_note(rng)
        limit, overlap = rng.choice([1, 7, 40, 300]), rng.randint(0, 3)
        chunks = chunk_note(1, text, limit, overlap)
        covered: set[int] = set()
        for chunk in chunks:
            assert chunk.text == text[chunk.start:chunk.end], f"seed {seed}: chunk {chunk.position} is not its place in the note"
            assert 0 < len(chunk.text) <= limit, f"seed {seed}: chunk {chunk.position} has {len(chunk.text)} characters, limit {limit}"
            covered.update(range(chunk.start, chunk.end))
        lost = [place for place, char in enumerate(text) if not char.isspace() and place not in covered]
        assert not lost, f"seed {seed}: the characters at {lost[:5]} are in no chunk"


# ---------- PDFs ----------

FOOTER = "Riverbend Clinic, page"


def names() -> Iterator[str]:
    """A different word for each line and table row, so each can be found again. No digits: a margin line that differs
    from another only in its digits counts as a running footer."""
    number = 0
    while True:
        number += 1
        yield "zq" + "".join("abcdefghij"[int(digit)] for digit in str(number)) + "qz"


def random_layout(rng: random.Random) -> list[Item]:
    """Pages with a running header, a footer with the page number, headings, paragraphs, tables and single margin lines.

    Every heading has text or a table under it, and no two headings follow each other: the splitter drops the words of a
    heading with nothing under it (test_a_heading_with_nothing_under_it_makes_no_chunk)."""
    layout: list[Item] = []
    name = names()
    pages = rng.randint(2, 4)
    page, top = 0, 1000.0

    def add(text: str, size: float = 11, bold: bool = False, margin: bool = False, gap: float = 1) -> None:
        nonlocal top
        layout.append(Line(page, text.strip(), size, bold, top + gap, top + gap + size, margin))
        top += gap + size

    def new_page() -> None:
        nonlocal page, top
        page, top = page + 1, 0.0
        add("Riverbend Clinic", margin=True)
        if rng.random() < 0.3:
            add(f"{next(name)} kept, it is on one page only", size=8, margin=True, gap=20)

    def end_page() -> None:
        add(f"{FOOTER} {page} of {pages}", size=8, margin=True, gap=20)

    new_page()
    while True:
        if rng.random() < 0.2:
            add(f"{next(name)} heading", size=13, bold=True, gap=20)
        if rng.random() < 0.25:
            columns = rng.randint(1, 4)
            rows = [[next(name), *(rng.choice(["", random_text(rng, rng.randint(1, 6), SPACES)]) for _ in range(columns))]
                    for _ in range(rng.randint(1, 8))]
            layout.append(Table(page, top + 20, rows))
            top += 20 + 12 * len(rows)
        else:
            count = rng.randint(1, 8)
            page_break = rng.randint(1, 20)  # before this line, if the paragraph has it: it goes on over the page break
            for number in range(count):
                if number == page_break and page < pages:
                    end_page()
                    new_page()
                start = rng.choice(["", "3. ", "small "]) if number else ""
                end = "." if number == count - 1 else rng.choice(["", "", ".", "satis-"])  # the last line is never a heading
                add(f"{start}{next(name)} {random_text(rng, rng.randint(0, 12), SPACES).strip()}{end}", gap=1 if number else 20)
        if rng.random() < 0.3:
            end_page()
            if page == pages:
                return layout
            new_page()


def bare(text: str) -> str:
    """Without spaces and hyphens: the splitter cleans those on purpose."""
    return "".join(char for char in text if not char.isspace() and char != "-")


def named(text: str) -> str:
    """The name of a line or a table row."""
    return next(word for word in text.split() if word.startswith("zq"))


def check_text(layout: list[Item], chunks: list[PdfChunk], limit: int, where: str) -> None:
    """The text chunks, read in order, are exactly the lines that are not a title or dropped on purpose."""
    titles = " ".join(chunk.section_title or "" for chunk in chunks)
    lines = [item for item in layout if isinstance(item, Line) and not item.text.startswith("Riverbend Clinic")]
    title_lines = [line for line in lines if named(line.text) in titles.split()]
    for line in title_lines:
        assert bare(line.text) in bare(titles), f"{where}: part of the title {line.text!r} is lost"
    body = [line for line in lines if line not in title_lines]
    texts = [chunk for chunk in chunks if chunk.kind == "text"]
    assert "".join(bare(chunk.text) for chunk in texts) == "".join(bare(line.text) for line in body), f"{where}: the text is not the same"
    page_of = [line.page for line in body for _ in bare(line.text)]
    place = 0
    for chunk in texts:
        assert len(chunk.text) <= limit, f"{where}: chunk {chunk.position} has {len(chunk.text)} characters, limit {limit}"
        # bare() leaves out a hyphen: it is on the page before it
        start = place - 1 if chunk.text.startswith("-") and place else place
        pages = page_of[start:place + len(bare(chunk.text))]
        assert not pages or chunk.page in pages, f"{where}: chunk {chunk.position} says page {chunk.page}, its text is on {sorted(set(pages))}"
        place += len(bare(chunk.text))


def check_tables(layout: list[Item], chunks: list[PdfChunk], mode: TableMode, limit: int, where: str) -> None:
    """Every row is in a chunk of its table's page, under its header. Only a row that can't be cut may go over the limit."""
    tables = {named(table.rows[0][0]): table for table in layout if isinstance(table, Table)}
    found: dict[str, list[str]] = {name: [] for name in tables}
    for chunk in chunks:
        if chunk.kind == "text":
            continue
        header, *rows = [word for word in chunk.text.split() if word.startswith("zq")]
        assert header in tables and chunk.page == tables[header].page, f"{where}: chunk {chunk.position} has the wrong header or page"
        expected = [row for row in tables[header].rows if row[0] in (header, *rows)]
        assert bare(chunk.text) == "".join(bare("".join(row)) for row in expected), f"{where}: chunk {chunk.position} is not its rows"
        if chunk.kind == "table_row":
            assert chunk.parent_position is not None and len(rows) == 1, f"{where}: row chunk {chunk.position} has no table"
            parent = chunks[chunk.parent_position]
            assert parent.kind == "table" and chunk.text.split("\n")[-1] in parent.text, f"{where}: chunk {chunk.position} has the wrong table"
        elif mode == "whole":
            assert len(chunk.text) <= limit or len(rows) <= 1, f"{where}: table chunk {chunk.position} is over the limit"
        if chunk.kind == "table_row" or mode == "whole":
            found[header] += rows
        else:
            assert rows == [row[0] for row in tables[header].rows[1:]], f"{where}: table chunk {chunk.position} is not the whole table"
    for header, table in tables.items():
        assert found[header] == [row[0] for row in table.rows[1:]], f"{where}: a row of the table {header} is lost"


@pytest.mark.parametrize("mode", get_args(TableMode))
def test_a_pdf_loses_no_text_and_every_chunk_is_on_its_page(mode: TableMode) -> None:
    for seed in range(LAYOUTS):
        rng = random.Random(seed)
        layout = random_layout(rng)
        limit = rng.choice([25, 80, 300, 1600])
        chunks = chunk_pdf(layout, mode, limit)
        where = f"seed {seed}, limit {limit}"
        assert [chunk.position for chunk in chunks] == list(range(len(chunks))), f"{where}: the positions are not 0, 1, 2 ..."
        check_text(layout, chunks, limit, where)
        check_tables(layout, chunks, mode, limit, where)

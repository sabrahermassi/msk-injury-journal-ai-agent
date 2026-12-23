"""What a PDF page looks like, not only what it says: lines with their font and position, and tables with their rows.

The chunker (pdf_chunker.py) finds headings from this: a heading is a short line in bold or in a larger font. It is read
in the same pass as the text check, inside the same child process (pdf_check.py), so the time limit and the parser
defence cover it too. This file only reads; it makes no decision about sections. Nothing here logs the text.
"""

from collections import Counter
from dataclasses import dataclass
from typing import Any

MARGIN = 0.07  # the top and bottom 7% of a page hold running headers, footers and page numbers
MIN_GAP = 8.0  # points of empty space between two columns of text
COLUMN_BAND = (0.35, 0.65)  # the gap between two columns sits in the middle of the page
MIN_SIDE = 0.15  # each side of the gap holds at least this share of the page's characters


@dataclass(frozen=True)
class Line:
    page: int  # from 1
    text: str
    size: float  # the font size in points
    bold: bool  # every character of the line is in a bold font
    top: float
    bottom: float
    in_margin: bool  # in the top or bottom margin of the page


@dataclass(frozen=True)
class Table:
    page: int
    top: float
    rows: list[list[str]]  # row 0 is the header row; an empty cell is ""


Item = Line | Table


def column_gap(chars: list[dict[str, Any]], width: float) -> float | None:
    """The x position of the gap between two columns of text, or None when the page has one column.

    A gap counts when no character on the page covers a band of at least MIN_GAP points in the middle of the page,
    and both sides hold real text. A line that crosses the middle (a title across the page) means no gap.
    """
    if not chars:
        return None
    covered = sorted((char["x0"], char["x1"]) for char in chars)
    low, high = width * COLUMN_BAND[0], width * COLUMN_BAND[1]
    edge = low
    for start, end in covered:
        if start - edge >= MIN_GAP and start <= high:
            middle = float((edge + start) / 2)
            left = sum(1 for char in chars if char["x1"] <= middle)
            right = sum(1 for char in chars if char["x0"] >= middle)
            if min(left, right) >= MIN_SIDE * len(chars):
                return middle
        edge = max(edge, end)
        if edge > high:
            break
    return None


def lines_of(page: Any, number: int, height: float) -> list[Line]:
    """The text lines of a page (or of part of it), top to bottom."""
    lines = []
    for raw in page.extract_text_lines(return_chars=True):
        text = raw["text"].strip()
        letters = [char for char in raw["chars"] if char["text"].strip()]
        if not text or not letters:
            continue
        sizes = Counter(round(char["size"], 1) for char in letters)
        lines.append(
            Line(
                page=number,
                text=text,
                size=sizes.most_common(1)[0][0],
                bold=all("bold" in char["fontname"].lower() for char in letters),
                top=float(raw["top"]),
                bottom=float(raw["bottom"]),
                in_margin=raw["top"] < height * MARGIN or raw["bottom"] > height * (1 - MARGIN),
            )
        )
    return lines


def clean_cell(cell: str | None) -> str:
    return " ".join((cell or "").split())


def read_page(page: Any, number: int) -> list[Item]:
    """The lines and tables of one page in reading order: two columns are read left, then right."""
    height = float(page.height)
    tables = []
    for found in page.find_tables():
        rows = [[clean_cell(cell) for cell in row] for row in found.extract()]
        rows = [row for row in rows if any(row)]
        if rows:
            tables.append((found.bbox, Table(page=number, top=float(found.bbox[1]), rows=rows)))

    def outside_tables(obj: dict[str, Any]) -> bool:  # a table's text is its rows, not lines
        if obj.get("object_type") != "char":
            return True
        centre_x, centre_y = (obj["x0"] + obj["x1"]) / 2, (obj["top"] + obj["bottom"]) / 2
        return not any(box[0] <= centre_x <= box[2] and box[1] <= centre_y <= box[3] for box, _ in tables)

    body = page.filter(outside_tables)
    body_chars = [
        char for char in body.chars if char["text"].strip() and height * MARGIN <= char["top"] and char["bottom"] <= height * (1 - MARGIN)
    ]
    split = column_gap(body_chars, float(page.width))
    items: list[Item]
    if split is None:
        items = [*lines_of(body, number, height), *(table for _, table in tables)]
        items.sort(key=lambda item: item.top)
        return items

    def in_margin(obj: dict[str, Any]) -> bool:
        return bool(obj["top"] < height * MARGIN or obj["bottom"] > height * (1 - MARGIN))

    # A table across both columns ends a band: a band is read left, then right, then its table.
    # Text beside a table falls in the band that starts at the table's top, so it is read after the table and never lost.
    across = sorted((entry for entry in tables if entry[0][0] < split < entry[0][2]), key=lambda entry: entry[0][1])
    bands: list[tuple[float, float, Table | None]] = []
    low = -1.0
    for box, table in across:
        bands.append((low, box[1], table))
        low = box[1]
    bands.append((low, height + 1, None))
    items = []
    for low, high, table_after in bands:

        def in_band(obj: dict[str, Any], low: float = low, high: float = high) -> bool:
            return bool(low - 0.5 <= obj["top"] < high - 0.5)

        # Header and footer lines span the page, so the left column reads them whole and the right column skips them.
        left = page.filter(
            lambda obj, in_band=in_band: outside_tables(obj) and (obj.get("object_type") != "char" or (in_band(obj) and (in_margin(obj) or obj["x1"] <= split + 0.5)))
        )
        right = page.filter(
            lambda obj, in_band=in_band: outside_tables(obj) and (obj.get("object_type") != "char" or (in_band(obj) and not in_margin(obj) and obj["x0"] >= split - 0.5))
        )
        # A table in one column is read with that column, at its place among the column's lines.
        inside = [(box, table) for box, table in tables if (box, table) not in across and low - 0.5 <= box[1] < high - 0.5]
        left_tables = [table for box, table in inside if (box[0] + box[2]) / 2 < split]
        right_tables = [table for box, table in inside if (box[0] + box[2]) / 2 >= split]
        left_items: list[Item] = [*lines_of(left, number, height), *left_tables]
        right_items: list[Item] = [*lines_of(right, number, height), *right_tables]
        left_items.sort(key=lambda item: item.top)
        right_items.sort(key=lambda item: item.top)
        items += [*left_items, *right_items]
        if table_after is not None:
            items.append(table_after)
    return items

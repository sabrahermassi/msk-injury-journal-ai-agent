"""Text sizes in the web app follow the browser's setting (no px), and nothing is smaller than 12px (0.75rem)."""

import re
from pathlib import Path

WEB = Path(__file__).parents[1] / "web" / "src"
NAMED = {f"var(--text-{name})" for name in ("body", "secondary", "small", "read", "card", "section")}


def allowed(value: str) -> bool:
    rem = re.fullmatch(r"([\d.]+)rem", value)  # headings
    return value in NAMED or (rem is not None and float(rem[1]) >= 0.75)


def test_text_sizes_are_readable() -> None:
    wrong = [
        f"{path.relative_to(WEB)}: {value}"
        for path in sorted(WEB.rglob("*.css"))
        for value in re.findall(r"font-size:\s*([^;}]+)", path.read_text(encoding="utf-8"))
        if not allowed(value.strip())
    ]
    assert not wrong, "Use a --text-* size, or rem of 0.75 or more for a heading:\n" + "\n".join(wrong)

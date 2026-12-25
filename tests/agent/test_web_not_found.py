"""The page matches the refusal word for word, to offer a search under it."""

from pathlib import Path

from app.ask_notes.answer import NOT_FOUND


def test_the_page_knows_the_refusal() -> None:
    web = Path(__file__).parents[2] / "web" / "src" / "agent" / "api.ts"
    assert f'export const NOT_FOUND = "{NOT_FOUND}";' in web.read_text(encoding="utf-8")

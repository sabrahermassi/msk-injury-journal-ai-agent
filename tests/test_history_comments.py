"""A comment or docstring in app/ gives the reason itself, never the history of the project ("fix list #7", "step 9").

tests/history_comments.txt holds today's count per file, and the counts can only go down.
"""

import ast
import io
import re
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
COUNTS = ROOT / "tests" / "history_comments.txt"
HISTORY = re.compile(
    r"\bfix\s+list\b"
    r"|\bfix\s+(?:[b-z]|(?-i:A))\b"  # "fix C", but not "fix a typo"
    r"|\bsteps?\s+\d+[a-z]?\b"
    r"|\breview:|\(review\)|\bcoderabbit\b|\bui\s+test",
    re.IGNORECASE,
)
WHAT_TO_DO = "Write the reason itself (a measured number, a safety reason, an odd behaviour), or delete the comment."


def comments_and_docstrings(source: str) -> list[tuple[int, str]]:
    """Each comment and docstring with its first line. Other strings are not read: they can be prompts or messages."""
    found = [(token.start[0], token.string) for token in tokenize.generate_tokens(io.StringIO(source).readline)
             if token.type == tokenize.COMMENT]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            text = ast.get_docstring(node, clean=False)
            if text is not None:
                found.append((node.body[0].lineno, text))
    return found


def history_in(source: str) -> list[str]:
    """Every history mention, as "line 12: fix list"."""
    return [f"line {line + text.count(chr(10), 0, match.start())}: {match.group()}"
            for line, text in sorted(comments_and_docstrings(source)) for match in HISTORY.finditer(text)]


def problems(root: Path, counts: dict[str, int]) -> list[str]:
    """A file over its count, or under it: then the count must go down too, so it can only shrink."""
    now = {path.relative_to(root).as_posix(): history_in(path.read_text(encoding="utf-8"))
           for path in sorted((root / "app").rglob("*.py"))}
    found = []
    for name in sorted(now.keys() | counts.keys()):
        mentions, allowed = now.get(name, []), counts.get(name, 0)
        if len(mentions) > allowed:
            found.append(f"{name} has {len(mentions)} mentions of the project's history, {allowed} allowed. {WHAT_TO_DO}\n    "
                         + "\n    ".join(mentions))
        elif len(mentions) < allowed:
            new = f"lower its count from {allowed} to {len(mentions)}" if mentions else "remove its line"
            found.append(f"{name} has fewer history comments now: {new} in tests/history_comments.txt.")
    return found


def saved_counts() -> dict[str, int]:
    lines = COUNTS.read_text(encoding="utf-8").splitlines()
    return {name: int(count) for count, name in (line.split(maxsplit=1) for line in lines)}


def test_no_new_history_comments() -> None:
    found = problems(ROOT, saved_counts())
    assert not found, "\n".join(found)


# ---------- the check itself, on made-up files ----------

@pytest.mark.parametrize("words", [
    "Fix list #7", "fix C", "Fix A: retry", "Step 9", "step 6b", "steps 1 and 2", "Review: too long", "kept (review)", "CodeRabbit", "ui test",
])
def test_history_is_found_in_a_comment_and_in_a_docstring_but_not_in_a_string(words: str) -> None:
    assert len(history_in(f"x = 1  # {words}\n")) == 1
    assert len(history_in(f'def f() -> None:\n    """Saves it.\n\n    {words}\n    """\n')) == 1
    assert history_in(f'x = "{words}"\n') == []


@pytest.mark.parametrize("comment", [
    "2. The slow part", "the next step", "so the model can fix a guess like 'knees'", "the reviewer reads it", "Project 4.1", "prefix c",
])
def test_a_normal_comment_passes(comment: str) -> None:
    assert history_in(f"x = 1  # {comment}\n") == []


def test_the_count_of_a_file_can_only_go_down(tmp_path: Path) -> None:
    file = tmp_path / "app" / "a.py"
    file.parent.mkdir()
    file.write_text("# step 1\nx = 1\n# fix list #2\n", encoding="utf-8")
    assert problems(tmp_path, {"app/a.py": 2}) == []
    (over,) = problems(tmp_path, {"app/a.py": 1})
    assert "line 1: step 1" in over and "line 3: fix list" in over and WHAT_TO_DO in over
    (unlisted,) = problems(tmp_path, {})
    assert "2 mentions" in unlisted and "0 allowed" in unlisted
    (under,) = problems(tmp_path, {"app/a.py": 3})
    assert "from 3 to 2" in under
    file.write_text("x = 1\n", encoding="utf-8")
    (clean,) = problems(tmp_path, {"app/a.py": 2})
    assert "remove its line" in clean
    file.unlink()
    assert len(problems(tmp_path, {"app/a.py": 2})) == 1  # a deleted file leaves the list too

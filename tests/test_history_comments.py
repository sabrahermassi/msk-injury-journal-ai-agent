"""A comment or docstring gives the reason itself, never the history of the project ("fix list #7", "step 9")."""

import ast
import re
import subprocess
from pathlib import Path

import pytest

from tests.comments import SUFFIXES, comments

ROOT = Path(__file__).parents[1]
CHECKED = ("app", "api/src", "api/tests", "web/src", "web/e2e", "tests")
ITSELF = "tests/test_history_comments.py"  # it names what it refuses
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
    found = [(line, comment.text) for line, comment in comments("a.py", source).items()]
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


def mentions(name: str, source: str) -> list[str]:
    """In Python: comments and docstrings. Elsewhere: comments."""
    if name.endswith(".py"):
        return history_in(source)
    return [f"line {number}: {match.group()}" for number, comment in sorted(comments(name, source).items())
            for match in HISTORY.finditer(comment.text)]


def test_no_history_comments() -> None:
    files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", *CHECKED], cwd=ROOT, capture_output=True,
                           text=True, check=True)
    found = [f"{name} {mention}" for name in files.stdout.splitlines()
             if name.endswith(SUFFIXES) and name != ITSELF and (ROOT / name).is_file()
             for mention in mentions(name, (ROOT / name).read_text(encoding="utf-8"))]
    assert not found, f"{WHAT_TO_DO}\n" + "\n".join(found)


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


def test_other_files_are_checked_in_their_comments_only() -> None:
    source = "// step 1\nconst a = 'step 2';\n{/* fix list */}\nconst b = 2; // step 3\n"
    assert mentions("a.ts", source) == ["line 1: step 1", "line 3: fix list", "line 4: step 3"]

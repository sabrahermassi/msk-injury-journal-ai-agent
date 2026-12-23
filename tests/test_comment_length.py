"""A comment is at most two lines, and a line that holds one is at most 130 characters. Docstrings are not counted."""

import subprocess
from pathlib import Path

import pytest

from tests.comments import SUFFIXES, comments

ROOT = Path(__file__).parents[1]
MAX_LINES = 2
MAX_WIDTH = 130
OWNERS_FILES = ".claude/hooks/"  # only the owner may change these
DIRECTIVES = ("# noqa", "# type: ignore")  # they only work on the line they are about, so their own length is limited instead
MAX_DIRECTIVE = 60


def too_long(name: str, source: str) -> list[str]:
    lines, found, run, previous = source.split("\n"), [], 0, 0
    for number, comment in sorted(comments(name, source).items()):
        run = (run + 1 if number == previous + 1 else 1) if comment.alone else 0
        previous = number
        if run == MAX_LINES + 1:
            found.append(f"line {number - MAX_LINES}: more than {MAX_LINES} lines")
        directive = comment.text.startswith(DIRECTIVES) and len(comment.text) <= MAX_DIRECTIVE
        if len(lines[number - 1]) > MAX_WIDTH and not directive:
            found.append(f"line {number}: {len(lines[number - 1])} characters")
    return found


def test_comments_are_short() -> None:
    files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True)
    found = [f"{name} {problem}" for name in files.stdout.splitlines()
             if name.endswith(SUFFIXES) and not name.startswith(OWNERS_FILES) and (ROOT / name).is_file()
             for problem in too_long(name, (ROOT / name).read_text(encoding="utf-8"))]
    assert not found, "Say only the reason the code can't show, or move it to the docs.\n" + "\n".join(found)


LONG = "a" * 130


@pytest.mark.parametrize(("name", "source", "count"), [
    ("a.py", "# a\n# b\nx = 1\n# c\n", 0),
    ("a.py", "# a\n# b\n# c\n# d\n", 1),
    ("a.py", "x = 1  # a\ny = 2  # b\nz = 3  # c\n", 0),
    ("a.py", f"x = 1  # {LONG}", 1),
    ("a.py", 'x = """\n# a\n# b\n# c\n"""\n', 0),
    ("a.sh", "#!/usr/bin/env bash\n# a\n# b\n", 0),
    ("a.css", "/* a\n   b\n   c */\nx\n", 1),
    ("a.tsx", "{/* a */}\n// b\nconst x = 1;\n", 0),
    ("a.ts", f"const x = 1; // {LONG}", 1),
    ("a.py", f"x = '{LONG}'  # noqa: TID251 - the one place", 0),
    ("a.py", f"x = 1  # noqa: TID251 - {LONG}", 1),
    ("a.ts", f"const url = 'http://{LONG}';", 0),
    ("a.ts", "const x = `\n// a\n// b\n// c\n`;\n", 0),
    ("a.tsx", "<p>Don't</p>\n// a\n// b\n// c\n", 1),
    ("a.sql", f"  -- {LONG}", 1),
    ("a.sh", "cat <<X\nDon't\nX\n# a\n# b\n# c\n", 1),
    ("a.sh", "cat <<'X'\n# a\n# b\n# c\nX\n", 0),
    ("a.sh", "echo it\\'s 'a\\' <<<word\n# a\n# b\n# c\n", 1),
])
def test_the_check_itself(name: str, source: str, count: int) -> None:
    assert len(too_long(name, source)) == count


@pytest.mark.parametrize(("name", "source"), [
    ("a.tsx", "<p>Type a ` here</p>\n// a\n"),
    ("a.ts", "const re = /`/g;\n// a\n"),
    ("a.css", "/* a\n"),
    ("a.sh", "cat <<X\n# a\n"),
])
def test_a_file_that_cannot_be_read_to_its_end_fails_the_check(name: str, source: str) -> None:
    with pytest.raises(ValueError, match="never closes"):
        too_long(name, source)

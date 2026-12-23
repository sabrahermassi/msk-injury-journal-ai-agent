"""Prints the Claude model that answers an "@claude" comment on a pull request.

Reads the changed files from stdin, one per line. The comment is the first argument.
Sonnet only when every file is on the SIMPLE list. Anything else gets Opus: a file not on the list, no files, or a
comment that asks for "opus". So a new kind of file gets the stronger review until someone adds it here.
"""

import re
import sys

OPUS = "claude-opus-5-6"
SONNET = "claude-sonnet-5-6"

SIMPLE = [re.compile(pattern) for pattern in (
    r"README\.md",
    r"docs/(?!redesign/).+\.(md|png)",  # docs/redesign/ holds the design and the threat model
    r"web/src/.+\.(css|woff2)",
    r"web/public/.+\.svg",
    r"web/src/(App|journal/Failed|journal/NoteList)\.tsx",  # the components that never call the API
    r"web/e2e/.+\.spec\.ts",
    r"tests/(?!core/)\w+/test_\w+\.py",  # tests/core/ and the top of tests/ check the database, the guards and the evals
)]


def pick_model(files: list[str], comment: str = "") -> str:
    if re.search(r"\bopus\b", comment, re.IGNORECASE):
        return OPUS
    simple = bool(files) and all(any(pattern.fullmatch(file) for pattern in SIMPLE) for file in files)
    return SONNET if simple else OPUS


if __name__ == "__main__":
    print(pick_model(sys.stdin.read().splitlines(), " ".join(sys.argv[1:])))

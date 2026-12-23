"""Find the comments in a source file, on their own line or after code, and never the text inside a string."""

import io
import tokenize
from typing import NamedTuple

SLASH = (".ts", ".tsx", ".js", ".mjs")
SUFFIXES = (".py", ".sh", ".sql", ".css", *SLASH)
JSX_WRAPPING = ("", "{", "}", "{}")  # what is left of a line that only holds {/* a comment */}


class Comment(NamedTuple):
    text: str
    alone: bool  # nothing else on the line


def comments(name: str, source: str) -> dict[int, Comment]:
    """Line number -> the comment on that line."""
    suffix = name[name.rfind("."):]
    return _python(source) if suffix == ".py" else _other(suffix, source)


def _python(source: str) -> dict[int, Comment]:
    return {token.start[0]: Comment(token.string, not token.line[:token.start[1]].strip())
            for token in tokenize.generate_tokens(io.StringIO(source).readline)
            if token.type == tokenize.COMMENT and not token.string.startswith("#!")}


def _other(suffix: str, source: str) -> dict[int, Comment]:
    line_mark = "//" if suffix in SLASH else {".sql": "--", ".sh": "#"}.get(suffix)
    blocks = suffix != ".sh"
    found, quote, in_block = {}, "", False
    for number, line in enumerate(source.split("\n"), start=1):
        code, comment, i = "", "", 0
        while i < len(line):
            if in_block:
                end = line.find("*/", i)
                stop = len(line) if end < 0 else end + 2
                comment, in_block, i = comment + line[i:stop], end < 0, stop
            elif quote:
                step = 2 if line[i] == "\\" else 1
                code, quote, i = code + line[i:i + step], "" if line[i] == quote else quote, i + step
            elif blocks and line.startswith("/*", i):
                in_block = True
            elif line_mark and line.startswith(line_mark, i) and (suffix != ".sh" or i == 0 or line[i - 1].isspace()):
                if not (number == 1 and line.startswith("#!")):
                    comment += line[i:]
                break
            else:
                quote = line[i] if line[i] in "\"'`" else ""
                code, i = code + line[i], i + 1
        if suffix in SLASH and quote != "`":  # ' and " end with the line, so an apostrophe in JSX text stops there
            quote = ""
        if comment or (in_block and not code.strip()):
            found[number] = Comment(comment, code.strip() in JSX_WRAPPING)
    return found

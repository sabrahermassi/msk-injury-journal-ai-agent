"""Find the comments in a source file, on their own line or after code, and never the text inside a string."""

import io
import re
import tokenize
from typing import NamedTuple

SLASH = (".ts", ".tsx", ".js", ".mjs")
SUFFIXES = (".py", ".sh", ".sql", ".css", *SLASH)
JSX_WRAPPING = ("", "{", "}", "{}")  # what is left of a line that only holds {/* a comment */}
HEREDOC = re.compile(r"<<(?!<)-?\s*(['\"]?)(\w+)\1")


class Comment(NamedTuple):
    text: str
    alone: bool  # nothing else on the line


def comments(name: str, source: str) -> dict[int, Comment]:
    """Line number -> the comment on that line. ValueError if the file can't be read to its end."""
    suffix = name[name.rfind("."):]
    return _python(source) if suffix == ".py" else _other(name, suffix, source)


def _python(source: str) -> dict[int, Comment]:
    return {token.start[0]: Comment(token.string, not token.line[:token.start[1]].strip())
            for token in tokenize.generate_tokens(io.StringIO(source).readline)
            if token.type == tokenize.COMMENT and not token.string.startswith("#!")}


def _other(name: str, suffix: str, source: str) -> dict[int, Comment]:
    line_mark = "//" if suffix in SLASH else {".sql": "--", ".sh": "#"}.get(suffix)
    blocks = suffix != ".sh"
    found, quote, in_block, heredoc_end = {}, "", False, ""
    for number, line in enumerate(source.split("\n"), start=1):
        if heredoc_end and not quote:  # a here-document is text, whatever it holds
            heredoc_end = "" if line.strip() == heredoc_end else heredoc_end
            continue
        code, comment, i = "", "", 0
        while i < len(line):
            if in_block:
                end = line.find("*/", i)
                stop = len(line) if end < 0 else end + 2
                comment, in_block, i = comment + line[i:stop], end < 0, stop
            elif quote:
                step = 2 if line[i] == "\\" and not (suffix == ".sh" and quote == "'") else 1
                code, quote, i = code + line[i:i + step], "" if line[i] == quote else quote, i + step
            elif line[i] == "\\":
                code, i = code + line[i:i + 2], i + 2
            elif suffix == ".sh" and line[i - 1:i] != "<" and (opened := HEREDOC.match(line, i)):
                heredoc_end, code, i = opened.group(2), code + opened.group(), opened.end()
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
    if quote or in_block or heredoc_end:  # a stray backtick would hide every comment below it, and the checks would pass
        raise ValueError(f"{name}: a string or block comment never closes, so the comments after it can't be read")
    return found

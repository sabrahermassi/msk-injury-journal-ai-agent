"""Runs before every Bash, Edit and Write call of Claude Code (see .claude/settings.json). Exit code 2 refuses the call.

It refuses: a push to main, a force push, deleting a remote branch, merging a pull request, and a change to
.github/workflows/, .claude/hooks/ or .claude/settings*.json. To change one of those on purpose, the owner edits it, or
removes this hook from settings.json for a while.

It reads the command as text, so it stops mistakes, not a command built to get around it. The real protection of main is
the branch rule on GitHub. Standard library only, and it runs on the Mac's own Python 3.9.
"""

import json
import os
import re
import shlex
import subprocess
import sys

PROTECTED = re.compile(r"\.github/workflows|\.claude/hooks|\.claude/settings[^/\s]*\.json")  # what a command or a path names
PROTECTED_FILES = [":(top)" + path for path in (".github/workflows", ".claude/hooks", ".claude/settings*.json")]  # the same, for git
PROTECTED_NAMES = ".github/workflows/, .claude/hooks/ or .claude/settings*.json"
FORCE = {"-f", "--force", "--force-if-includes", "--mirror", "--all"}
DELETE = {"-d", "--delete"}
READERS = {"cat", "ls", "head", "tail", "grep", "rg", "wc"}
GIT_READERS = {"diff", "log", "show", "status", "blame", "grep", "ls-files"}
TOPLEVEL = "$(git rev-parse --show-toplevel)"  # a cd to it stays on the same branch
UNCLEAR = "the guard cannot check "  # a refusal that says how to write the command instead
HEREDOC = re.compile(r"(<<-?\s*(['\"]?)(\w+)\2[^\n]*)\n.*?^\s*\3\s*$", re.DOTALL | re.MULTILINE)  # its text is data, its first line is a command
SCRIPT = re.compile(r"\b(python[\d.]*|bash|sh|zsh|node|ruby|perl)\b")  # programs that run a heredoc's text


def git(cwd, *args):
    done = subprocess.run(["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=5)
    return done.stdout.strip() if done.returncode == 0 else ""


def commands(text):
    """Each simple command of a shell line, as words. Quoted text stays one word, so a message about a push is no push."""
    lexer = shlex.shlex(HEREDOC.sub(r"\1\n", text).replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    for word in lexer:
        if word and set(word) <= set(";&|()"):
            if words:
                yield words
            words = []
        else:
            words.append(word)
    if words:
        yield words


def program(words):
    """Drop `NAME=value` and the rtk wrapper from the front."""
    while words and (re.match(r"^\w+=", words[0]) or words[0] in ("rtk", "proxy", "command", "env", "then", "do", "{", "!")):
        words = words[1:]
    return words


def push_refusal(args, branch):
    flags = {a.split("=")[0] for a in args if a.startswith("--")}
    groups = [a[1:].split("o")[0] for a in args if re.match(r"-[^-]", a)]  # -fu is -f and -u; what follows -o is its value
    flags |= {"-" + letter for group in groups for letter in group}
    if flags & FORCE or "--force-with-lease" in flags:
        return "a force push, or a push of every branch"
    if flags & DELETE:
        return "deleting a remote branch"
    refs = [a for a in args if not a.startswith("-")][1:]  # the first one is the remote
    for ref in refs or ["HEAD"]:
        if ref.startswith("+"):
            return "a force push"
        source, _, target = ref.partition(":")
        if ":" in ref and not source:
            return "deleting a remote branch"
        target = target or source
        if target in ("HEAD", "@"):
            if branch is None:
                return UNCLEAR + "a push that does not name its branch, after a cd or a branch switch. Name the branch in the push"
            target = branch
        if target.replace("refs/heads/", "") == "main":
            return "a push to main"
    return None


def move(folders, path):
    """The folders `cd path` or `git -C path` may lead to. [None] when the text does not say which, such as `cd $DIR`."""
    if path == TOPLEVEL:
        found = [git(folder, "rev-parse", "--show-toplevel") for folder in folders if folder]
    else:
        path = os.path.expanduser(path)
        found = [os.path.join(folder or "/", path) for folder in folders if folder or os.path.isabs(path)]
    return [os.path.realpath(folder) for folder in found if folder and os.path.isdir(folder)] or [None]


def only_reads(words):
    """True for a command such as `git diff` or `cat` that writes no file."""
    reads = words[0] in READERS or (words[0] == "git" and words[1:2] and words[1] in GIT_READERS)
    return bool(reads) and not any(">" in word for word in words)


def bash_refusal(command, cwd):
    try:
        found = list(commands(command))
    except ValueError:  # quotes that don't close: the shell would refuse it too
        return None
    folders = [cwd or os.getcwd()]  # every folder a later command may run in: the shell can skip a `cd`, or it can fail
    moved = False  # an earlier command may have changed the folder or the branch
    # True when an earlier command in the same line, or a script in a heredoc, names a protected file: it may write there
    names_protected = any(PROTECTED.search(m.group()) and SCRIPT.search(command[:m.start()].rpartition("\n")[2]) for m in HEREDOC.finditer(command))
    for words in filter(None, map(program, found)):
        if words[0] == "cd":
            path = next((w for w in words[1:] if not w.startswith("-") or w == "-"), "~")
            folders = folders + move(folders, path)
            moved = moved or path != TOPLEVEL
        if words[0] == "gh":
            line = " ".join(words)
            names = [w for before, w in zip(words, words[1:]) if not w.startswith("-") and before not in ("-R", "--repo")]  # gh pr -R owner/repo merge
            if names[:2] == ["pr", "merge"] or (names[:1] == ["api"] and re.search(r"pulls/\d+/merge\b|/merges\b|mergePullRequest", line)):
                return "merging a pull request"
        if words[0] == "git":
            here, rest = folders, words[1:]
            while rest and rest[0].startswith("-"):  # git -C folder, git -c name=value
                if rest[0] == "-C" and len(rest) > 1:
                    here = move(here, rest[1])
                rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
            action, args = (rest[0], rest[1:]) if rest else ("", [])
            if action in ("switch", "checkout") and "--" not in args:
                moved = True
            if action == "push":
                branch = None if moved or not here[0] else git(here[0], "branch", "--show-current")
                reason = push_refusal(args, branch)
                if reason:
                    return reason
            if action in ("add", "commit"):
                if None in here:
                    return UNCLEAR + "a commit in a folder it cannot work out. Write the folder's full path"
                for folder in here:
                    merging = git(folder, "rev-parse", "-q", "--verify", "MERGE_HEAD")  # main's own changes to them may come in with a merge
                    if not merging and (names_protected or git(folder, "status", "--porcelain", "--", *PROTECTED_FILES)):
                        return "committing a change to " + PROTECTED_NAMES
        names_protected = names_protected or (any(PROTECTED.search(word) for word in words) and not only_reads(words))
    return None


def refusal(call):
    tool, given = call.get("tool_name"), call.get("tool_input") or {}
    if tool == "Bash":
        return bash_refusal(given.get("command") or "", call.get("cwd"))
    if PROTECTED.search(os.path.normpath(given.get("file_path") or "")):
        return "editing " + PROTECTED_NAMES
    return None


if __name__ == "__main__":
    try:
        reason = refusal(json.load(sys.stdin))
    except Exception as error:  # any exit code but 2 lets the call run, so a check that fails must refuse it
        reason = "the check itself failed (" + type(error).__name__ + ")"
    if reason:
        advice = "." if reason.startswith(UNCLEAR) else ". Do not get around it: stop and tell the owner."
        print("Blocked by .claude/hooks/guard.py: " + reason + advice, file=sys.stderr)
        sys.exit(2)

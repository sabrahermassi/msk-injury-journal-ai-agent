"""Runs before every Bash, Edit and Write call of Claude Code (see .claude/settings.json). Exit code 2 refuses the call.

It refuses: a push to main, a force push, deleting a remote branch, merging a pull request, and a change to
.github/workflows/. To change a workflow on purpose, the owner edits it, or removes this hook from settings.json for a while.

It reads the command as text, so it stops mistakes, not a command built to get around it. The real protection of main is
the branch rule on GitHub. Standard library only, and it runs on the Mac's own Python 3.9.
"""

import json
import os
import re
import shlex
import subprocess
import sys

WORKFLOWS = ".github/workflows"
FORCE = {"-f", "--force", "--force-if-includes", "--mirror", "--all"}
DELETE = {"-d", "--delete"}
CREATE = {"-b", "-B", "--orphan"}  # git checkout flags that make a new branch
HEREDOC = re.compile(r"(<<-?\s*(['\"]?)(\w+)\2[^\n]*)\n.*?^\s*\3\s*$", re.DOTALL | re.MULTILINE)  # its text is data, its first line is a command
SCRIPT = re.compile(r"\b(python[\d.]*|bash|sh|zsh|node|ruby|perl)\b")  # programs that run a heredoc's text


def git(cwd, *args):
    done = subprocess.run(["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=5)
    return done.stdout.strip() if done.returncode == 0 else ""


def commands(text):
    """Each simple command of a shell line, as words, and each `(` and `)` on its own. Quoted text stays one word, so a
    message about a push is no push."""
    lexer = shlex.shlex(HEREDOC.sub(r"\1\n", text).replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    for word in lexer:
        if word and set(word) <= set(";&|()"):
            if words:
                yield words
            words = []
            yield from ([sign] for sign in word if sign in "()")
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
    flags = {a.split("=")[0] for a in args if a.startswith("-")}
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
                return "a push from a folder the guard cannot work out (name the branch in the push)"
            target = branch
        if target.replace("refs/heads/", "") == "main":
            return "a push to main"
    return None


def move(folder, path):
    """The folder after `cd path` or `git -C path`. None when the text does not say which one, such as `cd $DIR`."""
    if path == "$(git rev-parse --show-toplevel)":
        return git(folder, "rev-parse", "--show-toplevel") or None if folder else None
    path = os.path.expanduser(path)
    if not folder and not os.path.isabs(path):
        return None
    there = os.path.join(folder or "/", path)
    return os.path.realpath(there) if os.path.isdir(there) else None


def restores_files(folder, args, names):
    """True for `git checkout README.md` and `git checkout main README.md`: they leave the branch as it is."""
    if not folder or CREATE & set(args):
        return False
    if git(folder, "rev-parse", "-q", "--verify", "refs/heads/" + names[0]):
        names = names[1:]
    return any(git(folder, "ls-files", "--", name) for name in names)


def bash_refusal(command, cwd):
    try:
        found = list(commands(command))
    except ValueError:  # quotes that don't close: the shell would refuse it too
        return None
    folder = cwd or os.getcwd()
    outside = []  # the folders to go back to: a `cd` inside ( ) ends with it
    switched = {}  # worktree -> the branch an earlier command in the same line switched to
    # True when an earlier command in the same line, or a script in a heredoc, names the workflows folder: it may write there
    names_workflows = any(WORKFLOWS in m.group() and SCRIPT.search(command[:m.start()].rpartition("\n")[2]) for m in HEREDOC.finditer(command))
    for words in map(program, found):
        if words == ["("]:
            outside.append(folder)
        if words == [")"] and outside:
            folder = outside.pop()
        if words[:1] == ["cd"]:
            folder = move(folder, next((w for w in words[1:] if not w.startswith("-") or w == "-"), "~"))
        if words[:1] == ["gh"]:
            line = " ".join(words)
            names = [w for before, w in zip(words, words[1:]) if not w.startswith("-") and before not in ("-R", "--repo")]  # gh pr -R owner/repo merge
            if names[:2] == ["pr", "merge"] or (names[:1] == ["api"] and re.search(r"pulls/\d+/merge\b|/merges\b|mergePullRequest", line)):
                return "merging a pull request"
        if words[:1] == ["git"]:
            here, rest = folder, words[1:]
            while rest and rest[0].startswith("-"):  # git -C folder, git -c name=value
                if rest[0] == "-C" and len(rest) > 1:
                    here = move(here, rest[1])
                rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
            action, args = (rest[0], rest[1:]) if rest else ("", [])
            if action in ("switch", "checkout", "push"):
                worktree = git(here, "rev-parse", "--show-toplevel") if here else None
            if action in ("switch", "checkout") and "--" not in args:
                names = [a for a in args if not a.startswith("-")]
                if names and not (action == "checkout" and restores_files(here, args, names)):
                    switched[worktree] = names[0]  # the branch a later push in the same line would use
            if action == "push":
                branch = switched.get(worktree)
                if branch is None and here:
                    branch = git(here, "branch", "--show-current")
                reason = push_refusal(args, branch)
                if reason:
                    return reason
            if action in ("add", "commit"):
                if not here:
                    return "a commit in a folder the guard cannot work out (write the folder's full path)"
                merging = git(here, "rev-parse", "-q", "--verify", "MERGE_HEAD")  # main's own workflow changes may come in with a merge
                if not merging and (names_workflows or git(here, "status", "--porcelain", "--", ":(top)" + WORKFLOWS)):
                    return "committing a change to .github/workflows/"
        names_workflows = names_workflows or any(WORKFLOWS in word for word in words)
    return None


def refusal(call):
    tool, given = call.get("tool_name"), call.get("tool_input") or {}
    if tool == "Bash":
        return bash_refusal(given.get("command") or "", call.get("cwd"))
    if WORKFLOWS + "/" in (given.get("file_path") or ""):
        return "editing .github/workflows/"
    return None


if __name__ == "__main__":
    try:
        reason = refusal(json.load(sys.stdin))
    except Exception as error:  # any exit code but 2 lets the call run, so a check that fails must refuse it
        reason = "the check itself failed (" + type(error).__name__ + ")"
    if reason:
        print("Blocked by .claude/hooks/guard.py: " + reason + ". Do not get around it: stop and tell the owner.", file=sys.stderr)
        sys.exit(2)

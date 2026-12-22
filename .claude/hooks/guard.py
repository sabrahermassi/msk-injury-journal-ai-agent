"""Runs before every Bash, Edit and Write call of Claude Code (see .claude/settings.json). Exit code 2 refuses the call.

It refuses: a push to main, a force push, deleting a remote branch, merging a pull request, and a change to
.github/workflows/. To change a workflow on purpose, the owner edits it, or removes this hook from settings.json for a while.

It reads the command as text, so it stops mistakes, not a command built to get around it. The real protection of main is
the branch rule on GitHub. Standard library only, and it runs on the Mac's own Python 3.9.
"""

import json
import re
import shlex
import subprocess
import sys

WORKFLOWS = ".github/workflows"
FORCE = {"-f", "--force", "--force-if-includes", "--mirror", "--all"}
DELETE = {"-d", "--delete"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?^\s*\2\s*$", re.DOTALL | re.MULTILINE)  # its text is data, not commands


def git(cwd, *args):
    done = subprocess.run(["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=5)
    return done.stdout.strip() if done.returncode == 0 else ""


def commands(text):
    """Each simple command of a shell line, as words. Quoted text stays one word, so a message about a push is no push."""
    lexer = shlex.shlex(HEREDOC.sub("\n", text).replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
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
            target = branch
        if target.replace("refs/heads/", "") == "main":
            return "a push to main"
    return None


def bash_refusal(command, cwd):
    try:
        found = list(commands(command))
    except ValueError:  # quotes that don't close: the shell would refuse it too
        return None
    branch = git(cwd, "branch", "--show-current")
    for words in map(program, found):
        if words[:1] == ["gh"]:
            line = " ".join(words)
            if words[1:3] == ["pr", "merge"] or (words[1:2] == ["api"] and re.search(r"pulls/\d+/merge\b|/merges\b|mergePullRequest", line)):
                return "merging a pull request"
        if words[:1] != ["git"]:
            continue
        rest = words[1:]
        while rest and rest[0].startswith("-"):  # git -C folder, git -c name=value
            rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
        action, args = (rest[0], rest[1:]) if rest else ("", [])
        if action in ("switch", "checkout") and args and "--" not in args:
            names = [a for a in args if not a.startswith("-")]
            branch = names[0] if names else branch  # the branch a later push in the same line would use
        if action == "push":
            reason = push_refusal(args, branch)
            if reason:
                return reason
        merging = git(cwd, "rev-parse", "-q", "--verify", "MERGE_HEAD")  # main's own workflow changes may come in with a merge
        if action in ("add", "commit") and not merging and git(cwd, "status", "--porcelain", "--", WORKFLOWS):
            return "committing a change to .github/workflows/"
    return None


def refusal(call):
    tool, given = call.get("tool_name"), call.get("tool_input") or {}
    if tool == "Bash":
        return bash_refusal(given.get("command") or "", call.get("cwd"))
    if WORKFLOWS + "/" in (given.get("file_path") or ""):
        return "editing .github/workflows/"
    return None


if __name__ == "__main__":
    reason = refusal(json.load(sys.stdin))
    if reason:
        print("Blocked by .claude/hooks/guard.py: " + reason + ". Do not get around it: stop and tell the owner.", file=sys.stderr)
        sys.exit(2)

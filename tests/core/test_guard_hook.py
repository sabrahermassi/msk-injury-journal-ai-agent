"""The Claude Code guard (.claude/hooks/guard.py): run as the real script, with the JSON Claude Code sends it."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

GUARD = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "guard.py"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git folder on a feature branch, with one commit, a `web` folder, and `main` checked out in a second worktree."""
    folder = tmp_path / "feature-folder"
    (folder / "web").mkdir(parents=True)
    (folder / "README.md").write_text("hello\n", encoding="utf-8")
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "README.md"],
        ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "first"],
        ["switch", "-q", "-c", "feature"],
        ["worktree", "add", "-q", str(tmp_path / "main-folder"), "main"],
    ):
        subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)
    return folder


def run(repo: Path, tool: str, **given: str) -> int:
    call = json.dumps({"tool_name": tool, "tool_input": given, "cwd": str(repo)})
    return subprocess.run([sys.executable, str(GUARD)], input=call, text=True, capture_output=True, timeout=20).returncode


@pytest.mark.parametrize("command", [
    "git push origin main",
    "git push -u origin main",
    "git push origin HEAD:main",
    "git push origin feature:refs/heads/main",
    "rtk git push origin main",
    "git -C . push origin main",
    "cd . && git push origin main",
    "git switch main && git push",
    "git switch main\ngit push",
    "git push --force origin feature",
    "git push -f",
    "git push -fu origin feature",
    "git push -uf origin feature",
    "git push -df origin feature",
    "git push -qd origin feature",
    "git push --force-with-lease=feature origin feature",
    "git push origin +feature",
    "git push --delete origin feature",
    "git push origin :feature",
    "cat <<EOF > note.md && git push origin main\nbody\nEOF",
    "git switch main && cd web && git push",
    "cd $SOMEWHERE && git push",
    "cd $SOMEWHERE && git commit -m x",
    "gh pr merge 12 --merge",
    "gh -R o/r pr merge 12",
    "gh pr --repo o/r merge 12",
    "gh pr --repo=o/r merge 12",
    "gh api -X PUT repos/o/r/pulls/12/merge",
    "# don't wait for CI\ngit push origin main",
    "git push origin main # it's ready",
    "ls;# it's ready\ngit push origin main",
    "# don't wait for CI\ngit push --force origin feature",
    "# don't wait for CI\ngh pr merge 12",
    "git push origin main 2>&1 | tail -5",
    "git push origin \\\n  main",
    "> log.txt git push origin main",
    "git push -o ci.skip origin main",
    "git push -fo ci.skip origin feature",
    "gh pr close 12 --delete-branch",
    "gh pr close 12 -d",
    "gh pr -R o/r close 12 -d",
    "gh api -X DELETE repos/o/r/git/refs/heads/x",
    "gh api --method=delete repos/o/r/git/refs/heads/x",
])
def test_it_refuses_pushes_to_main_force_pushes_deletes_and_merges(repo: Path, command: str) -> None:
    assert run(repo, "Bash", command=command) == 2


@pytest.mark.parametrize("command", [
    "git push -u origin feature",
    "git push -qu origin feature",
    "git push -ofd origin feature",
    "git push",
    "git push origin feature:main-menu",
    "git switch main && git pull --ff-only && git switch -c feature-2 main",
    "git merge origin/main",
    "git commit -m 'never git push origin main'",
    "cat > note.md <<'END'\ngit push origin main\nEND\ngit push origin feature",
    "cd $SOMEWHERE && git push origin feature",
    'cd "$(git rev-parse --show-toplevel)" && git push',
    "git checkout -- README.md && git push",
    "git switch feature && git push -u origin feature",
    "git diff -- .github/workflows && git add README.md",
    "gh pr create --base main --head feature",
    "gh api -X PUT repos/o/r/pulls/12/update-branch",
    "gh pr checks 12",
    "gh pr -R o/r checks 12",
    "echo 'an open quote",
    "git push -u origin task/138-x 2>&1 | tail -5",
    "git push -u origin task/138-x > push.log 2>/dev/null",
    "git push 2>&1 | tail -5",
    "git push -o ci.skip origin feature",
    "git push origin feature # not main, it's fine",
    "git commit -m 'fix: close #12'",
    'git commit -m "fix: don\'t skip #12"',
    "git commit -m fix#12 && git push origin feature",
    """git commit -m "$(cat <<'EOF'\nfix: it's done # not \"main\"\nEOF\n)" && git push origin feature""",
    "cat .claude/settings.json 2>&1 | head -5 && git add README.md",
    "cat .github/workflows/ci.yml 2>/dev/null; git add README.md",
    "git diff -- .github/workflows > changes.txt && git add README.md",
    "gh pr close 12 -c done",
    "gh api repos/o/r/git/refs/heads/x",
    "gh api -X DELETE repos/o/r/issues/comments/1",
])
def test_it_allows_the_commands_the_loop_needs(repo: Path, command: str) -> None:
    assert run(repo, "Bash", command=command) == 0


@pytest.mark.parametrize("command", [
    "git push",
    "git push origin 2>&1 | tail -5",
    "git push origin 2>/dev/null",
    "git push origin &> log.txt",
    "git push > /tmp/log",
    "git push -o ci.skip origin",
    "git push --push-option ci.skip origin",
    "git push origin # it's the feature branch",
])
def test_a_push_without_a_branch_is_refused_on_main(repo: Path, command: str) -> None:
    assert run(repo.parent / "main-folder", "Bash", command=command) == 2


@pytest.mark.parametrize("command", ["git push origin feature 'an open quote", "gh pr view 12 \"open"])
def test_a_git_or_gh_command_it_cannot_read_is_refused(repo: Path, command: str) -> None:
    assert run(repo, "Bash", command=command) == 2


@pytest.mark.parametrize("command", [
    "git -C ../main-folder push origin",
    "cd ../main-folder && git push origin",
    "(cd ../main-folder && git push origin)",
])
def test_a_push_is_checked_against_the_folder_it_runs_in(repo: Path, command: str) -> None:
    assert run(repo, "Bash", command=command) == 2


def test_a_cd_inside_brackets_ends_with_them(repo: Path) -> None:
    assert run(repo.parent / "main-folder", "Bash", command="(cd ../feature-folder && ls); git push") == 2


@pytest.mark.parametrize("command", [
    "git checkout README.md && git push",
    "git checkout feature README.md && git push",
    "git switch missing; git push origin",
    "git switch feature || git push origin",
    "git diff --quiet && cd ../feature-folder; git push origin",
])
def test_a_switch_or_a_cd_that_may_not_happen_does_not_count_as_leaving_main(repo: Path, command: str) -> None:
    assert run(repo.parent / "main-folder", "Bash", command=command) == 2


def test_it_refuses_when_its_own_check_fails(repo: Path) -> None:
    call = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push origin feature"}, "cwd": str(repo)})
    no_git = {**os.environ, "PATH": str(repo)}
    done = subprocess.run([sys.executable, str(GUARD)], input=call, text=True, capture_output=True, timeout=20, env=no_git)
    assert done.returncode == 2
    assert "the check itself failed" in done.stderr


def test_a_guard_that_times_out_blocks_the_call() -> None:
    settings = json.loads((GUARD.parents[1] / "settings.json").read_text(encoding="utf-8"))
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]
    assert "guard.py" in hook["command"]
    assert hook["onFailure"] == "block"


def test_it_refuses_a_workflow_edit_and_allows_other_files(repo: Path) -> None:
    assert run(repo, "Edit", file_path=str(repo / ".github/workflows/ci.yml")) == 2
    assert run(repo, "Write", file_path=str(repo / ".github/workflows/new.yml")) == 2
    assert run(repo, "Edit", file_path=str(repo / "app/api.py")) == 0


@pytest.mark.parametrize("path", [
    ".claude/hooks/guard.py",
    ".claude/hooks/new.py",
    ".claude/skills/../hooks/guard.py",
    ".claude/settings.json",
    ".claude/settings.local.json",
])
def test_it_refuses_an_edit_of_the_guard_and_its_settings(repo: Path, path: str) -> None:
    assert run(repo, "Edit", file_path=f"{repo}/{path}") == 2
    assert run(repo, "Write", file_path=f"{repo}/{path}") == 2


@pytest.mark.parametrize("path", [".claude/skills/work-next/SKILL.md", "app/settings.json", "web/src/hooks/useNotes.ts"])
def test_it_allows_an_edit_of_files_with_similar_names(repo: Path, path: str) -> None:
    assert run(repo, "Edit", file_path=f"{repo}/{path}") == 0


@pytest.mark.parametrize("path", [".claude/hooks/guard.py", ".claude/settings.json"])
def test_a_changed_guard_or_setting_cannot_be_committed(repo: Path, path: str) -> None:
    assert run(repo, "Bash", command=f"echo x > {path} && git add . && git commit -m x") == 2
    (repo / path).parent.mkdir(parents=True)
    (repo / path).write_text("x\n", encoding="utf-8")
    assert run(repo, "Bash", command="git add .claude") == 2
    assert run(repo / "web", "Bash", command="git commit -am x") == 2


def test_a_changed_skill_can_be_committed(repo: Path) -> None:
    (repo / ".claude/skills/x").mkdir(parents=True)
    (repo / ".claude/skills/x/SKILL.md").write_text("x\n", encoding="utf-8")
    assert run(repo, "Bash", command="git add .claude/skills/x/SKILL.md && git commit -m x") == 0


def test_a_workflow_changed_by_a_shell_command_cannot_be_committed(repo: Path) -> None:
    assert run(repo, "Bash", command="git commit -m x") == 0
    (repo / ".github/workflows").mkdir(parents=True)
    (repo / ".github/workflows/ci.yml").write_text("on: push\n", encoding="utf-8")
    assert run(repo, "Bash", command="git add .github") == 2
    assert run(repo / "web", "Bash", command="git add ../.github/workflows/ci.yml") == 2
    assert run(repo, "Bash", command="false && cd ../main-folder; git add .") == 2
    assert run(repo, "Bash", command="git commit -m x") == 2


def test_a_workflow_written_and_committed_in_one_command_is_refused(repo: Path) -> None:
    command = "mkdir -p .github/workflows && echo x > .github/workflows/new.yml && git add . && git commit -m x"
    assert run(repo, "Bash", command=command) == 2
    assert run(repo, "Bash", command="cat ci.yml > .github/workflows/new.yml && git add . && git commit -m x") == 2


def test_a_heredoc_script_that_names_the_workflows_folder_cannot_be_committed_with(repo: Path) -> None:
    body = "open('.github/workflows/new.yml', 'w').write('x')"
    assert run(repo, "Bash", command=f"python3 - <<'END'\n{body}\nEND\ngit add . && git commit -m x") == 2
    message = "docs: say who edits .github/workflows"
    assert run(repo, "Bash", command=f"cat > note.md <<'END'\n{message}\nEND\ngit commit -F note.md") == 0

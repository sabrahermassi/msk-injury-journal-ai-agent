"""scripts/review_model.py: which Claude model reviews a pull request."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.review_model import OPUS, SONNET, pick_model

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "scripts" / "review_model.py"


@pytest.mark.parametrize("file", [
    "README.md", "docs/journal/README.md", "docs/rag-evals/results.png", "web/src/index.css",
    "web/src/journal/JournalPage.css", "web/src/App.tsx", "web/e2e/ask.spec.ts", "tests/journal/test_highlights.py",
])
def test_a_simple_file_gets_sonnet(file: str) -> None:
    assert pick_model([file]) == SONNET


@pytest.mark.parametrize("file", [
    "app/agent/agent.py", "app/ask_notes/retrieve.py", "app/core/db.py", "app/core/query_log.sql",
    "api/src/app.ts", "api/tests/journal.test.ts", "web/src/agent/api.ts", "web/src/agent/AgentPage.tsx",
    "web/package.json", "web/vite.config.ts", "eval/agent/golden.json", "pyproject.toml", "uv.lock",
    ".github/workflows/ci.yml", "scripts/check.sh", "scripts/review_model.py", "CLAUDE.md",
    ".claude/skills/pr-review/SKILL.md", "docs/redesign/threat-model.md", "tests/fixed_evals.sha256",
    "tests/conftest.py", "tests/test_user_id.py", "tests/core/test_guard_hook.py",
    "a-new-folder/file.md", "app/README.md", "docs/../app/agent/agent.py",
])
def test_any_other_file_gets_opus(file: str) -> None:
    assert pick_model([file]) == OPUS


def test_one_critical_file_among_simple_ones_gets_opus() -> None:
    assert pick_model(["README.md", "docs/journal/README.md", "app/agent/agent.py"]) == OPUS


def test_no_files_gets_opus() -> None:
    assert pick_model([]) == OPUS


@pytest.mark.parametrize(("comment", "model"), [
    ("@claude review this PR", SONNET),
    ("@claude review this PR with opus", OPUS),
    ("@claude review this PR with Opus.", OPUS),
])
def test_the_comment_can_ask_for_opus(comment: str, model: str) -> None:
    assert pick_model(["README.md"], comment) == model


def test_a_component_on_the_simple_list_never_calls_the_api() -> None:
    """A call added later to one of them must take it off the list."""
    components = [path for path in (ROOT / "web" / "src").rglob("*.tsx")
                  if pick_model([path.relative_to(ROOT).as_posix()]) == SONNET]
    assert components
    for path in components:
        assert not re.search(r"\bfetch\(|\b(fetch|save|fix|upload|delete)[A-Z]", path.read_text(encoding="utf-8")), path.name


def test_the_script_reads_the_files_from_stdin() -> None:
    def run(files: str, *comment: str) -> str:
        return subprocess.run([sys.executable, SCRIPT, *comment], input=files, capture_output=True, text=True,
                              check=True, timeout=30).stdout.strip()

    assert run("README.md\ndocs/journal/README.md\n", "@claude review this PR") == SONNET
    assert run("README.md\napp/api.py\n", "@claude review this PR") == OPUS
    assert run("\n") == OPUS

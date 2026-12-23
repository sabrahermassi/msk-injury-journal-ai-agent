"""scripts/check.sh runs every check, even after one fails. uv, npm and unused.sh are fakes: nothing real runs."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "check.sh"
CHECKS = ("pytest", "mypy", "ruff", "unused", "api-tests", "api-types", "web-build", "web-lint", "web-browser")
FAKE = """#!/bin/sh
echo "$(basename "$PWD") $(basename "$0") $*" >> "$CALLS"
case "$*" in *"$FAIL_ON"*) echo "it broke"; exit 1;; esac
case "$*" in *pytest*) echo "SKIPPED [2] a.py: why"; echo "5 passed, 2 skipped in 1s";; test) echo "Test Files 1 skipped"; echo "Tests 9 passed | 3 skipped";; esac
"""


def run_checks(tmp_path: Path, fail_on: str = "nothing") -> tuple[subprocess.CompletedProcess[str], str]:
    repo, fakes, calls = tmp_path / "repo", tmp_path / "bin", tmp_path / "calls"
    for folder in (repo / "scripts", repo / "api", repo / "web", fakes):
        folder.mkdir(parents=True)
    shutil.copy(SCRIPT, repo / "scripts")
    for fake in (fakes / "uv", fakes / "npm", repo / "scripts" / "unused.sh"):
        fake.write_text(FAKE, encoding="utf-8")
        fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{fakes}:{os.environ['PATH']}", "CALLS": str(calls), "FAIL_ON": fail_on}
    done = subprocess.run([repo / "scripts" / "check.sh"], env=env, capture_output=True, text=True, timeout=30)
    return done, calls.read_text(encoding="utf-8")


def test_all_checks_run_and_the_skipped_tests_are_counted(tmp_path: Path) -> None:
    done, calls = run_checks(tmp_path)
    assert done.returncode == 0 and len(calls.splitlines()) == len(CHECKS)
    assert all(f"{name} " in done.stdout for name in CHECKS)
    assert "Failed checks: 0. Skipped tests: 5." in done.stdout  # 2 of pytest and 3 of Vitest, not its skipped file
    assert "No .env.test here" in done.stdout  # said, never silent


@pytest.mark.parametrize("broken", ["mypy", "ruff", "run lint", "pytest"])
def test_one_failed_check_fails_the_command_and_the_others_still_run(tmp_path: Path, broken: str) -> None:
    done, calls = run_checks(tmp_path, fail_on=broken)
    assert done.returncode == 1 and len(calls.splitlines()) == len(CHECKS)
    assert "Failed checks: 1." in done.stdout and "it broke" in done.stdout

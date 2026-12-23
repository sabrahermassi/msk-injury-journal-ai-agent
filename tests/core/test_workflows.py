"""D31 in docs/redesign/threat-model.md: every GitHub Action is pinned to a full commit, and every job sets `permissions`.

The workflow files are read as text, line by line: a YAML library would be a new dependency."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*[\"']?([^\s\"'#]+)")
PINNED = re.compile(r"@[0-9a-f]{40}$")
JOB = re.compile(r"^  ([\w-]+):\s*(?:#.*)?$")
JOB_PERMISSIONS = re.compile(r"^    permissions:")


def problems(name: str, text: str) -> list[str]:
    """What breaks D31 in one workflow file: the file, the line and how to fix it."""
    found: list[str] = []
    jobs: dict[str, int] = {}  # the jobs with no `permissions` seen yet, and their line
    job = ""
    in_jobs = False
    for number, line in enumerate(text.splitlines(), start=1):
        if re.match(r"\S", line) and not line.startswith("#"):
            in_jobs = line.startswith("jobs:")
        if (uses := USES.match(line)) and not uses[1].startswith("./") and not PINNED.search(uses[1]):
            found.append(f"{name}:{number}: {uses[1]} is not pinned. Use the full commit: "
                         "`gh api repos/<owner>/<action>/commits/<tag> --jq .sha`, with the version in a comment.")
        if in_jobs and (start := JOB.match(line)):
            job = start[1]
            jobs[job] = number
        elif in_jobs and JOB_PERMISSIONS.match(line):
            jobs.pop(job, None)
    found += [f"{name}:{number}: the job `{job}` has no `permissions`. Add the least it needs, for example "
              "`contents: read`." for job, number in jobs.items()]
    return found


def test_every_action_is_pinned_and_every_job_sets_permissions() -> None:
    assert WORKFLOWS, "no workflow files found"
    found = [problem for path in WORKFLOWS for problem in problems(path.name, path.read_text(encoding="utf-8"))]
    assert not found, "\n".join(found)


def test_the_claude_reviewer_asks_for_a_token_that_cannot_push_code() -> None:
    """The action ignores the job's `permissions` and asks for `contents: write` unless this input says otherwise."""
    text = (ROOT / ".github" / "workflows" / "claude.yml").read_text(encoding="utf-8")
    asked = re.search(r"^          additional_permissions: \|\n((?:            .+\n)+)", text, re.MULTILINE)
    assert asked and "contents: read" in [line.strip() for line in asked[1].splitlines()]


GOOD = f"""on:
  push:
jobs:
  test:
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@{"a" * 40}  # v4
      - uses: ./local-action
"""


def test_a_good_workflow_has_no_problems() -> None:
    assert problems("ci.yml", GOOD) == []


@pytest.mark.parametrize(("old", "new", "expected"), [
    ("a" * 40, "v4", "ci.yml:8: actions/checkout@v4 is not pinned"),
    ("a" * 40, "a" * 7, "ci.yml:8: actions/checkout@aaaaaaa is not pinned"),
    ("    permissions:\n      contents: read\n", "", "ci.yml:4: the job `test` has no `permissions`"),
])
def test_a_bad_workflow_is_named_with_its_line(old: str, new: str, expected: str) -> None:
    found = problems("ci.yml", GOOD.replace(old, new))
    assert len(found) == 1 and found[0].startswith(expected)

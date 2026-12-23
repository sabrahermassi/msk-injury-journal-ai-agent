"""The CI check that a pull request is linked to an issue (scripts/check_pr_issue.py)."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "check_pr_issue.py"
spec = importlib.util.spec_from_file_location("check_pr_issue", SCRIPT)
assert spec and spec.loader
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


@pytest.mark.parametrize(("body", "base", "linked", "expected"), [
    ("Closes #150", "main", 1, True),
    ("Part of #150", "main", 0, False),
    ("", "main", 0, False),
    ("Closes #150", "main", 0, False),  # the number is not an issue GitHub could link
    ("Closes #150", "task/149-label", 0, True),  # stacked: GitHub links it only once the base is main
    ("Part of #150", "task/149-label", 0, False),
    ("Not linked: a typo fix with no issue", "main", 0, True),
    ("Part of #150\r\nNot linked: more is left after the merge", "main", 0, True),
    ("Not linked:\n", "main", 0, False),  # a reason is needed
])
def test_a_pull_request_needs_an_issue_or_a_reason(body: str, base: str, linked: int, expected: bool) -> None:
    assert check.passes(body, base, "main", linked) is expected

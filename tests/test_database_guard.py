"""The check in tests/conftest.py that keeps the tests off every database but a *_test one."""

import os
import subprocess
import sys

import pytest

from tests.conftest import DATABASE_URLS, wrong_databases

TEST = "postgresql://u:secret@localhost/injury_test"
REAL = "postgresql://u:secret@localhost/injury_ai"


@pytest.mark.parametrize("env", [
    {},
    {"DATABASE_URL": ""},
    {"DATABASE_URL": TEST},
    {"DATABASE_URL": TEST, "READER_DATABASE_URL": TEST, "ADMIN_DATABASE_URL": TEST},
    {"DATABASE_URL": f"{REAL}?dbname=injury_test"},
])
def test_no_database_or_a_test_database_is_allowed(env: dict[str, str]) -> None:
    assert wrong_databases(env) == []


@pytest.mark.parametrize("url", [
    REAL,
    f"{TEST}?dbname=injury_ai",
    "postgresql://u:secret@localhost",
    "postgresql://[secret",
    "postgresql://u:a/secret@localhost/injury_ai",
    "postgresql://u:a/secret@localhost/injury_test",
])
@pytest.mark.parametrize("key", DATABASE_URLS)
def test_any_other_database_is_refused_without_showing_the_password(key: str, url: str) -> None:
    wrong = wrong_databases({"DATABASE_URL": TEST, "READER_DATABASE_URL": TEST, "ADMIN_DATABASE_URL": TEST, key: url})
    assert len(wrong) == 1 and wrong[0].startswith(key) and "secret" not in wrong[0]


def test_a_run_on_another_database_stops_before_the_first_test() -> None:
    env = {**{k: v for k, v in os.environ.items() if k not in DATABASE_URLS}, "DATABASE_URL": REAL}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/core/test_env.py"], env=env, capture_output=True, text=True, timeout=60)
    said = done.stdout + done.stderr
    assert done.returncode == 2 and "passed" not in said and "secret" not in said
    assert "'injury_ai'" in said and "createdb -U injury injury_test" in said

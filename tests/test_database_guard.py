"""The check in tests/conftest.py that keeps the tests off every database but a *_test one, and off the app's own users."""

import os
import subprocess
import sys

import pytest

from app.core.database_guard import DATABASE_URLS, ends_in
from tests.conftest import unsafe_urls

TEST = "postgresql://u_test:secret@localhost/injury_test"
REAL = "postgresql://u:secret@localhost/injury_ai"
OWNER = "postgresql://injury:secret@localhost/injury_test"


@pytest.mark.parametrize("env", [
    {},
    {"DATABASE_URL": ""},
    {"DATABASE_URL": TEST},
    {"DATABASE_URL": TEST, "READER_DATABASE_URL": TEST, "ADMIN_DATABASE_URL": TEST},
    {"DATABASE_URL": f"{REAL}?dbname=injury_test"},
    {"DATABASE_URL": OWNER, "READER_DATABASE_URL": TEST},  # without an admin URL, the owner's password is never set
    {"DATABASE_URL": TEST, "ADMIN_DATABASE_URL": OWNER},
])
def test_no_database_or_a_test_database_is_allowed(env: dict[str, str]) -> None:
    assert unsafe_urls(env) == []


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
    wrong = unsafe_urls({"DATABASE_URL": TEST, "READER_DATABASE_URL": TEST, "ADMIN_DATABASE_URL": TEST, key: url})
    assert len(wrong) == 1 and wrong[0].startswith(key) and "secret" not in wrong[0]


@pytest.mark.parametrize(("name", "ok"), [
    ("injury_test", True), ("a" * 58 + "_test", True), ("a" * 63 + "_test", False), ("é" * 30 + "_test", False), ("injury_ai", False),
])
def test_a_name_postgres_would_cut_is_not_a_test_name(name: str, ok: bool) -> None:
    assert ends_in(name, "_test") is ok  # 63 bytes at most, not 63 letters
    assert (unsafe_urls({"DATABASE_URL": f"postgresql://u:secret@localhost/{name}"}) == []) is ok


@pytest.mark.parametrize(("env", "key"), [
    ({"DATABASE_URL": OWNER, "READER_DATABASE_URL": "postgresql://injury_reader:secret@localhost/injury_test"}, "READER_DATABASE_URL"),
    ({"DATABASE_URL": OWNER, "READER_DATABASE_URL": f"{TEST}?user=injury_reader"}, "READER_DATABASE_URL"),
    ({"DATABASE_URL": "postgresql://injury_writer:secret@localhost/injury_test", "ADMIN_DATABASE_URL": OWNER}, "DATABASE_URL"),
])
def test_a_user_whose_password_the_tests_would_change_must_be_a_test_user(env: dict[str, str], key: str) -> None:
    assert unsafe_urls(env) == [f"{key} needs its own user, with a name that ends in _test"]


def test_a_run_on_another_database_stops_before_the_first_test() -> None:
    env = {**{k: v for k, v in os.environ.items() if k not in DATABASE_URLS}, "DATABASE_URL": REAL}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/core/test_env.py"], env=env, capture_output=True, text=True, timeout=60)
    said = done.stdout + done.stderr
    assert done.returncode == 2 and "passed" not in said and "secret" not in said
    assert "'injury_ai'" in said and "createdb -U injury injury_test" in said

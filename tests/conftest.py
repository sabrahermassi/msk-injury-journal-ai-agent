import os
import re
from collections.abc import Mapping

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from app.ask_notes import answer, guard
from app.core import query_log

DATABASE_URLS = ("DATABASE_URL", "READER_DATABASE_URL", "ADMIN_DATABASE_URL")


def is_test_name(name: str) -> bool:
    """Postgres cuts a longer name at 63 bytes, so its _test ending would be lost and another database opened."""
    return name.endswith("_test") and len(name.encode()) <= 63


def unsafe_urls(env: Mapping[str, str]) -> list[str]:
    """What is wrong with the database URLs that are set: each must name a *_test database, and a user whose password
    setup_db sets must be a *_test user, because users are shared by all databases on a server.
    Never shows a URL: it holds a password."""
    sets_password = {"READER_DATABASE_URL"} | ({"DATABASE_URL"} if env.get("ADMIN_DATABASE_URL") else set())
    wrong = []
    for key in DATABASE_URLS:
        if not env.get(key):
            continue
        try:
            info = conninfo_to_dict(env[key])  # read the way psycopg connects, ?dbname= and ?user= included
        except psycopg.ProgrammingError:
            wrong.append(f"{key} is not a valid database URL")
            continue
        name = str(info.get("dbname") or "")
        if not re.fullmatch(r"[\w-]+", name):  # empty, or a "/" in the password moved part of it into the name
            wrong.append(f"{key} has no plain database name")
        elif not is_test_name(name):
            wrong.append(f"{key} names the database {name!r}")
        elif key in sets_password and not is_test_name(str(info.get("user") or "")):
            wrong.append(f"{key} needs its own user, with a name that ends in _test")
    return wrong


def pytest_sessionstart() -> None:
    """Stop before the first test: the tests write and delete rows. Once per run, because some tests set fake URLs."""
    wrong = unsafe_urls(os.environ)
    if wrong:
        pytest.exit(
            f"The tests run only on a test database, whose name ends in _test (63 characters at most). {'; '.join(wrong)}.\n"
            "Create one with: docker compose exec db createdb -U injury injury_test\n"
            "Then run: uv run --env-file .env.test pytest -q -rs   (README.md, \"Test database\", says what goes in .env.test)",
            returncode=2,
        )


@pytest.fixture(autouse=True)
def saved_traces(monkeypatch: pytest.MonkeyPatch) -> list[query_log.QueryTrace]:
    """Every test: query log rows are collected in this list instead of written to Postgres.

    So running the tests never adds fake rows to your real query_log table.
    Tests of the real write (tests/core/test_query_log_db.py) put the real save back.
    """
    saved: list[query_log.QueryTrace] = []
    monkeypatch.setattr(query_log, "save", saved.append)
    return saved


@pytest.fixture(autouse=True)
def guard_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test: Llama Guard is off, even if your shell has GUARD_MODEL set, so no test calls Ollama.
    Tests of the guard (tests/ask_notes/test_guard.py) turn it on with a fake model."""
    monkeypatch.delenv("GUARD_MODEL", raising=False)
    guard.forget_verdicts()


@pytest.fixture(autouse=True)
def exact_path_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test: the exact path (a named doctor or date narrows the PDFs by SQL) does not open a database connection, so a
    test that fakes the search needs no Postgres. Tests of the exact path itself call app.ask_notes.exact_path directly."""
    monkeypatch.setattr(answer, "with_exact_filters", lambda question, filters, user_id, embed_model: filters)

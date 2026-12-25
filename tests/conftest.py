import os
from collections.abc import Iterator, Mapping

import pytest
from psycopg.conninfo import conninfo_to_dict

from app.agent import router as agent_router
from app.api import app
from app.ask_notes import answer, guard
from app.core import query_log
from app.core.accounts import User
from app.core.auth_router import current_user
from app.core.database_guard import DATABASE_URLS, ends_in, name_problem

TEST_USER = "test-user"


def unsafe_urls(env: Mapping[str, str]) -> list[str]:
    """What is wrong with the database URLs that are set: each must name a *_test database, and a user whose password
    setup_db sets must be a *_test user, because users are shared by all databases on a server.
    Never shows a URL: it holds a password."""
    sets_password = {"READER_DATABASE_URL"} | ({"DATABASE_URL"} if env.get("ADMIN_DATABASE_URL") else set())
    wrong = []
    for key in DATABASE_URLS:
        if not env.get(key):
            continue
        problem = name_problem(key, env[key], "_test")
        if problem:
            wrong.append(problem)
        elif key in sets_password and not ends_in(str(conninfo_to_dict(env[key]).get("user") or ""), "_test"):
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
    Tests of the real write (tests/core/test_query_log.py) put the real save back.
    """
    saved: list[query_log.QueryTrace] = []
    monkeypatch.setattr(query_log, "save", saved.append)
    return saved


@pytest.fixture(autouse=True)
def stored_cards_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test: forgetting chats after a delete opens no database connection, so a test that fakes the delete needs no
    Postgres. The real statement is tested in tests/agent/test_proposals.py."""
    monkeypatch.setattr(agent_router, "forget_questions", lambda user_id: None)


@pytest.fixture(autouse=True)
def guard_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test: Llama Guard is off, even if your shell has GUARD_MODEL set, so no test calls Ollama.
    Tests of the guard (tests/ask_notes/test_guard.py) turn it on with a fake model."""
    monkeypatch.delenv("GUARD_MODEL", raising=False)
    guard.forget_verdicts()


@pytest.fixture(autouse=True)
def default_callers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test: the default allowed Host names and Origins, even if your shell sets others, so the test clients
    on http://localhost are served. Tests of the settings (tests/core/test_allowed_callers.py) set their own."""
    monkeypatch.delenv("ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)


@pytest.fixture(autouse=True)
def exact_path_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test: the exact path (a named doctor or date narrows the PDFs by SQL) does not open a database connection, so a
    test that fakes the search needs no Postgres. Tests of the exact path itself call app.ask_notes.exact_path directly."""
    monkeypatch.setattr(answer, "with_exact_filters", lambda question, filters, user_id, embed_model: filters)


@pytest.fixture(autouse=True)
def logged_in() -> Iterator[None]:
    """Every test: the routes are called as TEST_USER, with no session and no database. Tests of the session itself
    use `real_sessions`."""
    app.dependency_overrides[current_user] = lambda: User(TEST_USER, "test-user@example.com")
    yield
    app.dependency_overrides.pop(current_user, None)


@pytest.fixture
def real_sessions(logged_in: None) -> None:
    """The routes look the session up, as in the running app."""
    app.dependency_overrides.pop(current_user)


@pytest.fixture
def eval_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """URLs that pass the evals' check, for a test that runs an eval's main() on fakes. Nothing connects to them."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/injury_eval")
    monkeypatch.setenv("READER_DATABASE_URL", "postgresql://r:p@localhost/injury_eval")
    monkeypatch.delenv("ADMIN_DATABASE_URL", raising=False)

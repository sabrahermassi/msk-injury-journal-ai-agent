"""Every database connection gives up on time, and calls that only read also limit their query. No database."""

import socket
import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from app.agent import facts, writes
from app.agent.agent import PendingWrite
from app.ask_notes import ingest, ingest_document
from app.core.db import CONNECT_TIMEOUT_S, READ_WAIT_LIMITS, connect, is_database_down
from app.rag_evals import bm25


class Stop(Exception):
    """Raised by the fake connect: the test needs only how it was called."""


@pytest.mark.parametrize(("read_limits", "options"), [(False, None), (True, READ_WAIT_LIMITS)])
@pytest.mark.parametrize("admin", [False, True])
def test_every_connection_has_the_time_limit(read_limits: bool, options: str | None, admin: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@localhost/none_test")
    monkeypatch.setattr(psycopg, "connect", lambda url, **kwargs: seen.update(kwargs))
    connect(with_vectors=False, read_limits=read_limits, admin=admin)
    assert seen["connect_timeout"] == CONNECT_TIMEOUT_S and seen.get("options") == options


def test_a_server_that_never_answers_is_database_down_in_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.socket() as silent:  # takes the connection, then says nothing
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        monkeypatch.setenv("DATABASE_URL", f"postgresql://nobody@127.0.0.1:{silent.getsockname()[1]}/none_test")
        started = time.monotonic()
        with pytest.raises(psycopg.OperationalError) as failed:
            connect()
    assert is_database_down(failed.value) and time.monotonic() - started < CONNECT_TIMEOUT_S + 3


PENDING = PendingWrite("addNote", {}, "key", True)


@pytest.mark.parametrize(("module", "read"), [
    # its first query: is this note saved already?
    (ingest, lambda: ingest.ingest_note("a note", "a-model", user_id="test-user")),
    (ingest, lambda: ingest.get_note(1, user_id="test-user")),
    (ingest_document, lambda: ingest_document.saved_document("hash", "a-model", "test-user")),
    (writes, lambda: writes.earlier_result(PENDING, "test-user", "hash")),
    (facts, lambda: facts.recall_facts("knee", "a-model", "test-user")),
    (facts, lambda: facts.list_facts("test-user")),
    (bm25, lambda: bm25.BM25Retriever("a-model", "test-user").search("knee", 5)),
])
def test_calls_that_only_read_limit_their_query(module: Any, read: Callable[[], Any], monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake(**kwargs: Any) -> None:
        seen.update(kwargs)
        raise Stop

    monkeypatch.setattr(module, "connect", fake)
    with pytest.raises(Stop):
        read()
    assert seen["read_limits"] is True

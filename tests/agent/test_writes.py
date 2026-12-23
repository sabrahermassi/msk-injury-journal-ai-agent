"""Step 7: a confirmed write runs once per idempotency key. Real Postgres, fake write tool.

The write tool here only counts its calls, so no model and no note is involved: the tests show
that the key alone stops a second run, including two requests at the same moment.
"""

import os
import threading
import time
import uuid
from collections.abc import Iterator

import pytest
from pydantic import BaseModel

from app.ask_notes.setup_db import setup_db
from app.agent.agent import PendingWrite
from app.agent.tools import Tool, ToolRegistry
from app.agent import writes
from app.agent.database import UnsafeQueryError
from app.agent.writes import STILL_RUNNING, KeyReusedError, WriteResult, confirm_write
from app.core.db import connect

# These tests need a real Postgres (docker compose up -d). Without DATABASE_URL they are skipped.
pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")


class ThingArgs(BaseModel):
    text: str


class CountingWrite:
    """A write tool that counts its runs. It can wait (to overlap two requests) or fail."""

    def __init__(self, wait: float = 0.0, failures: int = 0) -> None:
        self.wait, self.failures, self.runs = wait, failures, 0
        self.lock = threading.Lock()

    def __call__(self, args: ThingArgs) -> str:
        with self.lock:
            self.runs += 1
            run = self.runs
        time.sleep(self.wait)
        if run <= self.failures:
            raise ConnectionError("database down")
        return f"Saved thing {run}."


def registry_with(write: CountingWrite, user_id: str) -> ToolRegistry:
    registry = ToolRegistry(user_id)
    registry.register(Tool("saveThing", "Save a thing.", ThingArgs, write, writes=True))
    registry.register(Tool("readThing", "Read a thing.", ThingArgs, lambda args: "read"))
    return registry


def pending(text: str = "knee", key: str | None = None) -> PendingWrite:
    return PendingWrite("saveThing", {"text": text}, key or str(uuid.uuid4()))


@pytest.fixture
def user() -> Iterator[str]:
    """A unique user per test; its rows are deleted afterwards."""
    setup_db()
    user_id = f"test-{uuid.uuid4()}"
    yield user_id
    with connect(with_vectors=False) as conn:
        conn.execute("DELETE FROM write_requests WHERE user_id = %s", (user_id,))


def stored(user_id: str) -> list[tuple[str, str | None]]:
    with connect(with_vectors=False) as conn:
        rows = conn.execute("SELECT status, result FROM write_requests WHERE user_id = %s", (user_id,)).fetchall()
    return [(row[0], row[1]) for row in rows]


def test_the_same_key_twice_runs_once(user: str) -> None:
    write, request = CountingWrite(), pending()
    first = confirm_write(request, registry_with(write, user))
    second = confirm_write(request, registry_with(write, user))

    assert first == WriteResult("Saved thing 1.", "ran")
    assert second == WriteResult("Saved thing 1.", "replayed")  # the stored result, not a second run
    assert write.runs == 1
    assert stored(user) == [("done", "Saved thing 1.")]


def test_two_requests_at_the_same_moment_run_once(user: str) -> None:
    write, request = CountingWrite(wait=0.3), pending()
    barrier = threading.Barrier(2)
    results: list[WriteResult] = []

    def send() -> None:
        barrier.wait()  # both start together, like a double click
        results.append(confirm_write(request, registry_with(write, user)))

    threads = [threading.Thread(target=send) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert write.runs == 1
    # The second sender sees the claim while it runs ("still_running"), or, if it was slow, the stored result.
    assert sorted(result.outcome for result in results) in (["ran", "still_running"], ["ran", "replayed"])
    assert stored(user) == [("done", "Saved thing 1.")]
    assert confirm_write(request, registry_with(write, user)).outcome == "replayed"  # and after it finished


def test_different_keys_are_different_writes(user: str) -> None:
    write = CountingWrite()
    confirm_write(pending(), registry_with(write, user))
    confirm_write(pending(), registry_with(write, user))
    assert write.runs == 2


def test_a_key_reused_for_another_request_is_refused(user: str) -> None:
    write, key = CountingWrite(), str(uuid.uuid4())
    confirm_write(pending("knee", key), registry_with(write, user))
    with pytest.raises(KeyReusedError):
        confirm_write(pending("ankle", key), registry_with(write, user))
    assert write.runs == 1


def test_a_failed_write_releases_the_key_so_a_retry_runs(user: str) -> None:
    write, request = CountingWrite(failures=1), pending()
    with pytest.raises(ConnectionError):
        confirm_write(request, registry_with(write, user))
    assert stored(user) == []  # nothing claimed, nothing saved

    assert confirm_write(request, registry_with(write, user)) == WriteResult("Saved thing 2.", "ran")


def test_a_running_claim_is_not_run_again_until_it_is_stale(user: str) -> None:
    write, request = CountingWrite(), pending()
    confirm_write(request, registry_with(write, user))
    with connect(with_vectors=False) as conn:  # as if the first request crashed while running
        conn.execute("UPDATE write_requests SET status = 'running', result = NULL WHERE user_id = %s", (user,))

    assert confirm_write(request, registry_with(write, user)) == WriteResult(STILL_RUNNING, "still_running")
    assert write.runs == 1

    with connect(with_vectors=False) as conn:  # ten minutes later, the claim is stale
        conn.execute("UPDATE write_requests SET started_at = now() - interval '10 minutes' WHERE user_id = %s", (user,))
    assert confirm_write(request, registry_with(write, user)).outcome == "ran"
    assert write.runs == 2


def test_a_tool_that_only_reads_is_not_confirmed(user: str) -> None:
    with pytest.raises(ValueError, match="does not write"):
        confirm_write(PendingWrite("readThing", {"text": "x"}, str(uuid.uuid4())), registry_with(CountingWrite(), user))
    assert stored(user) == []


def make_stale(user_id: str) -> None:
    with connect(with_vectors=False) as conn:
        conn.execute("UPDATE write_requests SET started_at = now() - interval '10 minutes' WHERE user_id = %s", (user_id,))


def test_a_slow_owner_cannot_overwrite_the_claim_that_took_over(user: str) -> None:
    request, runs = pending(), []

    def slow_write(args: ThingArgs) -> str:
        runs.append(1)
        if len(runs) == 1:  # while A is still running past the stale limit, B takes the key over and finishes
            make_stale(user)
            assert confirm_write(request, registry) == WriteResult("Saved thing 2.", "ran")
        return f"Saved thing {len(runs)}."

    registry = ToolRegistry(user)
    registry.register(Tool("saveThing", "Save a thing.", ThingArgs, slow_write, writes=True))

    assert confirm_write(request, registry).outcome == "ran"  # A's write did happen
    assert stored(user) == [("done", "Saved thing 2.")]  # but B's recorded result is kept


def test_a_slow_owner_that_fails_cannot_release_the_new_claim(user: str) -> None:
    request, runs = pending(), []

    def slow_write(args: ThingArgs) -> str:
        runs.append(1)
        if len(runs) == 1:
            make_stale(user)
            confirm_write(request, registry)
            raise ConnectionError("database down")
        return "Saved thing 2."

    registry = ToolRegistry(user)
    registry.register(Tool("saveThing", "Save a thing.", ThingArgs, slow_write, writes=True))

    with pytest.raises(ConnectionError):
        confirm_write(request, registry)
    assert stored(user) == [("done", "Saved thing 2.")]  # A's failure did not delete B's row


def test_a_write_whose_result_was_not_recorded_still_reports_saved(user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    write, request, calls = CountingWrite(), pending(), []

    def flaky_connect(**kwargs: bool):  # type: ignore[no-untyped-def]
        calls.append(1)
        if len(calls) == 2:  # 1: claim, 2: record the result
            raise ConnectionError("database down")
        return connect(**kwargs)

    monkeypatch.setattr(writes, "connect", flaky_connect)
    assert confirm_write(request, registry_with(write, user)) == WriteResult("Saved thing 1.", "ran")
    assert stored(user) == [("running", None)]  # kept, not released: the same key can't run it again now
    assert confirm_write(request, registry_with(write, user)).outcome == "still_running"
    assert write.runs == 1


def test_a_confirmed_read_runs_without_a_key_row(user: str) -> None:
    """askDatabase with low confidence: the user said yes, it runs. Reading twice changes nothing."""
    registry = ToolRegistry(user)
    registry.register(Tool("countThings", "Count.", ThingArgs, lambda args: "23", confirm_if=lambda args: True))
    request = PendingWrite("countThings", {"text": "x"}, str(uuid.uuid4()), writes=False)
    assert confirm_write(request, registry) == WriteResult("23", "ran")
    assert stored(user) == []



def test_a_refused_confirmed_query_says_why_and_is_not_retried(user: str) -> None:
    def refuse(args: ThingArgs) -> str:
        raise UnsafeQueryError('the database refused the query: unknown column: column "bodypart" does not exist')

    registry = ToolRegistry(user)
    registry.register(Tool("countThings", "Count.", ThingArgs, refuse, confirm_if=lambda args: True))
    request = PendingWrite("countThings", {"text": "x"}, str(uuid.uuid4()), writes=False)
    result = confirm_write(request, registry)
    assert result.outcome == "refused" and 'column "bodypart" does not exist' in result.message

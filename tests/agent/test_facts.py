"""Step 6b: long-term facts in Postgres. Real database, fake embeddings: no Ollama."""

import os
import uuid
from collections.abc import Iterator

import pytest

from app.agent import facts
from app.ask_notes.setup_db import setup_db
from app.core.db import connect

# These tests need a real Postgres (docker compose up -d). Without DATABASE_URL they are skipped.
pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")

MODEL = "nomic-embed-text"
# Fake meaning: each fact points in its own direction; a question about hands points at "hand".
DIRECTIONS = {"hand": 0, "physio": 1, "run": 2}


def fake_vector(text: str) -> list[float]:
    vector = [0.0] * 768
    for word, slot in DIRECTIONS.items():
        if word in text.lower():
            vector[slot] = 1.0
    vector[767] = 0.01  # never all zeros
    return vector


@pytest.fixture
def embeds(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def fake_documents(texts: list[str], model: str) -> list[list[float]]:
        calls.extend(texts)
        return [fake_vector(text) for text in texts]

    def fake_query(text: str, model: str) -> list[float]:
        calls.append(text)
        return fake_vector(text)

    monkeypatch.setattr(facts, "embed_documents", fake_documents)
    monkeypatch.setattr(facts, "embed_query", fake_query)
    return calls


@pytest.fixture
def user() -> Iterator[str]:
    setup_db()
    user_id = f"test-{uuid.uuid4()}"
    yield user_id
    with connect() as conn:
        conn.execute("DELETE FROM memory_facts WHERE user_id = %s", (user_id,))


def test_the_same_fact_is_saved_once(embeds: list[str], user: str) -> None:
    first = facts.save_fact("I am right-handed.", MODEL, user)
    second = facts.save_fact("  i am RIGHT-handed.  ", MODEL, user)
    assert first[1] is True and second == (first[0], False)
    assert facts.list_facts(user) == [facts.Fact(first[0], "I am right-handed.")]


def test_a_new_embedding_model_refreshes_the_fact_and_keeps_its_id(embeds: list[str], user: str) -> None:
    fact_id, _ = facts.save_fact("I am right-handed.", MODEL, user)
    assert facts.save_fact("I am right-handed.", "new-model", user) == (fact_id, False)

    assert facts.recall_facts("Which hand?", "new-model", user) == [facts.Fact(fact_id, "I am right-handed.")]
    assert facts.recall_facts("Which hand?", MODEL, user) == []  # the old vector is gone
    assert facts.save_fact("I am right-handed.", "new-model", user) == (fact_id, False)  # same model: no change


def test_recall_returns_the_closest_facts_first(embeds: list[str], user: str) -> None:
    hand, _ = facts.save_fact("I am right-handed.", MODEL, user)
    physio, _ = facts.save_fact("My physio is on Tuesdays.", MODEL, user)
    facts.save_fact("I run 10 km on Sundays.", MODEL, user)

    recalled = facts.recall_facts("Which hand should I use?", MODEL, user, top_k=2)
    assert recalled[0] == facts.Fact(hand, "I am right-handed.")
    assert len(recalled) == 2
    assert facts.recall_facts("When is physio?", MODEL, user, top_k=1) == [facts.Fact(physio, "My physio is on Tuesdays.")]


def test_recall_with_no_facts_makes_no_embedding_call(embeds: list[str], user: str) -> None:
    assert facts.recall_facts("anything", MODEL, user) == []
    assert embeds == []


def test_users_never_see_each_others_facts(embeds: list[str], user: str) -> None:
    fact_id, _ = facts.save_fact("I am right-handed.", MODEL, user)
    other = f"test-{uuid.uuid4()}"
    assert facts.list_facts(other) == []
    assert facts.recall_facts("hand", MODEL, other) == []
    assert facts.forget_fact(fact_id, other) is False  # can't delete someone else's fact
    assert facts.list_facts(user) != []


def test_forget_deletes_one_fact(embeds: list[str], user: str) -> None:
    keep, _ = facts.save_fact("I am right-handed.", MODEL, user)
    drop, _ = facts.save_fact("My physio is on Tuesdays.", MODEL, user)
    assert facts.forget_fact(drop, user) is True
    assert facts.forget_fact(drop, user) is False
    assert [fact.id for fact in facts.list_facts(user)] == [keep]

import hashlib
import math
import os
import re
import uuid
from collections.abc import Iterator
from datetime import date, datetime

import pytest

from app.ask_notes.chunker import chunk_note
from app.ask_notes.ingest import content_hash
from app.ask_notes.setup_db import setup_db
from app.core.db import connect
from app.rag_evals.golden import load_notes

MODEL = "nomic-embed-text"


def fake_embedding(text: str) -> list[float]:
    """A stand-in for the embedding model: each word adds 1 to one of 768 slots (by its hash).

    Texts that share words get close vectors, so search behaves sensibly without Ollama.
    It only matches words, so it is NOT a real test of meaning: real numbers come from your machine.
    """
    vector = [0.0] * 768
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % 768] += 1.0
    length = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / length for v in vector]


def note_date(text: str) -> date:
    """The date on the note's first line ("March 3, 2026"), like the extraction model would find it."""
    return datetime.strptime(text.splitlines()[0].strip(), "%B %d, %Y").date()


@pytest.fixture
def eval_user(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The 20 test notes saved for a new user, with their dates, chunked by the real chunker, with fake embeddings.

    The question embedding is faked the same way. Deleted afterwards. Needs Postgres.
    """
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("needs DATABASE_URL (use --env-file .env.test, see README.md)")
    monkeypatch.setattr("app.ask_notes.retrieve.embed_query", lambda text, model: fake_embedding(text))
    setup_db()
    user_id = f"test-{uuid.uuid4()}"
    with connect() as conn:
        for text in load_notes().values():
            row = conn.execute(
                "INSERT INTO notes (user_id, content_hash, text, note_date) VALUES (%s, %s, %s, %s) RETURNING id",
                (user_id, content_hash(text), text, note_date(text)),
            ).fetchone()
            assert row is not None
            for c in chunk_note(row[0], text):
                conn.execute(
                    "INSERT INTO chunks (note_id, position, start_offset, end_offset, text, embedding, embed_model)"
                    " VALUES (%s, %s, %s, %s, %s, %s::vector, %s)",
                    (row[0], c.position, c.start, c.end, c.text, str(fake_embedding(c.text)), MODEL),
                )
    yield user_id
    with connect() as conn:
        conn.execute("DELETE FROM notes WHERE user_id = %s", (user_id,))

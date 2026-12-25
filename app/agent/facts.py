"""Project 4: long-term memory. Facts the user asked to keep, saved in Postgres across chats.

The chat's own memory lives in one chat and is gone when you quit. Here the user says "remember that I'm
right-handed"; the model proposes the rememberFact tool; the confirm gate asks the user; only a "y"
saves it. Each new question then recalls the closest few facts by meaning and puts them in the
quoted memory message (never the system message: a fact is still data, not rules).

The user lists and deletes facts at the bottom of the Ask page, or with /facts and /forget <id> in the terminal chat.
A fact's text is never logged.
"""

import hashlib
import logging
from dataclasses import dataclass

from app.core import audit
from app.core.cards import forget_card_questions
from app.core.db import connect
from app.core.embed import embed_documents, embed_query

logger = logging.getLogger(__name__)

RECALL_TOP_K = 3  # a handful of facts per question: few enough to keep the prompt short
MAX_FACT_CHARS = 300


@dataclass(frozen=True)
class Fact:
    id: int
    text: str


def fact_hash(text: str) -> str:
    """The same fact, ignoring case and spaces around it, gives the same hash."""
    return hashlib.sha256(text.strip().lower().encode("utf-8")).hexdigest()


def save_fact(text: str, embed_model: str, user_id: str) -> tuple[int, bool]:
    """Save one fact. Returns (id, created). Saving the same fact again changes nothing, unless the
    embedding model changed: then its vector is refreshed (same id), so recall with the new model finds it."""
    text = text.strip()
    vector = embed_documents([text], embed_model)[0]
    with connect() as conn:
        row = conn.execute(
            "INSERT INTO memory_facts (user_id, fact, content_hash, embedding, embed_model)"
            " VALUES (%s, %s, %s, %s::vector, %s)"
            " ON CONFLICT (user_id, content_hash) DO UPDATE"
            " SET embedding = EXCLUDED.embedding, embed_model = EXCLUDED.embed_model"
            " WHERE memory_facts.embed_model <> EXCLUDED.embed_model"
            " RETURNING id, (xmax = 0)",  # xmax = 0: the row was inserted, not updated
            (user_id, text, fact_hash(text), str(vector), embed_model),
        ).fetchone()
        if row is not None:
            if row[1]:
                audit.record(conn, "fact_saved", user_id, row[0])
            return int(row[0]), bool(row[1])
        existing = conn.execute(
            "SELECT id FROM memory_facts WHERE user_id = %s AND content_hash = %s", (user_id, fact_hash(text))
        ).fetchone()
    assert existing is not None
    return int(existing[0]), False


def recall_facts(question: str, embed_model: str, user_id: str, top_k: int = RECALL_TOP_K) -> list[Fact]:
    """The top_k facts closest in meaning to the question, best first. One embedding call."""
    with connect(read_limits=True) as conn:
        has_any = conn.execute(
            "SELECT 1 FROM memory_facts WHERE user_id = %s AND embed_model = %s LIMIT 1", (user_id, embed_model)
        ).fetchone()
        if has_any is None:  # no facts yet: skip the embedding call
            return []
        vector = embed_query(question, embed_model)
        rows = conn.execute(
            "SELECT id, fact FROM memory_facts WHERE user_id = %s AND embed_model = %s"
            " ORDER BY embedding <=> %s::vector LIMIT %s",
            (user_id, embed_model, str(vector), top_k),
        ).fetchall()
    return [Fact(int(row[0]), row[1]) for row in rows]


def list_facts(user_id: str) -> list[Fact]:
    with connect(read_limits=True) as conn:
        rows = conn.execute("SELECT id, fact FROM memory_facts WHERE user_id = %s ORDER BY id", (user_id,)).fetchall()
    return [Fact(int(row[0]), row[1]) for row in rows]


def forget_fact(fact_id: int, user_id: str) -> bool:
    """Delete one of this user's facts. False if there is no such fact for this user."""
    with connect() as conn:
        audit.lock_user(conn, user_id)
        deleted = conn.execute("DELETE FROM memory_facts WHERE id = %s AND user_id = %s", (fact_id, user_id)).rowcount
        if deleted:
            forget_card_questions(conn, user_id)
            audit.record(conn, "fact_deleted", user_id, fact_id)
    if deleted:
        logger.info("fact %s deleted", fact_id)
    return deleted == 1

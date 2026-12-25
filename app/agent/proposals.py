"""Writes and queries the agent proposed, kept in Postgres until the user presses Confirm or Cancel, or for 24 hours.

A row holds health text (the arguments and the question), so it is deleted as soon as it is not needed.
Every read is by user and chat id: another user's key is just an unknown one.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.core import audit
from app.core.db import connect

HOURS = 24


@dataclass(frozen=True)
class Card:
    """One stored proposal."""

    tool: str
    arguments: dict[str, Any]
    question: str | None  # None after a delete: nothing about the deleted thing is remembered
    running: bool  # a Confirm was already at work on it when this call came


def delete_expired() -> None:
    with connect(with_vectors=False) as conn:
        conn.execute("DELETE FROM proposals WHERE expires_at <= now()")


def save(user_id: str, conversation_id: str, key: str, tool: str, arguments: dict[str, Any], question: str | None) -> None:
    """Called before the page shows the card: a card with no row could never be confirmed."""
    with connect(with_vectors=False) as conn:
        audit.lock_user(conn, user_id)
        conn.execute("DELETE FROM proposals WHERE expires_at <= now()")
        conn.execute(
            "INSERT INTO proposals (user_id, key, conversation_id, tool, args, question, expires_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, now() + make_interval(hours => %s))",
            (user_id, key, conversation_id, tool, json.dumps(arguments, default=str), question, HOURS),
        )


def start(user_id: str, conversation_id: str, key: str) -> Card | None:
    """Mark the card as running, for a Confirm. None when it is unknown or ended.

    The row lock makes a Cancel at the same moment either remove the card first, or see that it is running."""
    with connect(with_vectors=False) as conn:
        row = conn.execute(
            "SELECT tool, args, question, running_since IS NOT NULL FROM proposals"
            " WHERE user_id = %s AND conversation_id = %s AND key = %s AND expires_at > now() FOR UPDATE",
            (user_id, conversation_id, key),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE proposals SET running_since = coalesce(running_since, now()) WHERE user_id = %s AND key = %s",
            (user_id, key),
        )
    return Card(*row)


def stop(user_id: str, key: str) -> None:
    """The Confirm that marked the card failed, so nothing is running."""
    with connect(with_vectors=False) as conn:
        conn.execute("UPDATE proposals SET running_since = NULL WHERE user_id = %s AND key = %s", (user_id, key))


def remove(user_id: str, conversation_id: str, key: str, outcome: str | Callable[[Card], str]) -> Card | None:
    """The user decided. outcome is what a Confirm did, or for a Cancel, how to tell it from the card. Only one caller
    gets the card, so the outcome is remembered and recorded once."""
    confirmed = isinstance(outcome, str)
    with connect(with_vectors=False) as conn:
        audit.lock_user(conn, user_id)
        row = conn.execute(
            "DELETE FROM proposals WHERE user_id = %s AND conversation_id = %s AND key = %s AND (expires_at > now() OR %s)"
            # a write claim counts too: the Confirm that failed may have unmarked a card another one is saving
            " RETURNING tool, args, question, running_since IS NOT NULL OR EXISTS (SELECT 1 FROM write_requests w"
            " WHERE w.user_id = proposals.user_id AND w.idempotency_key = proposals.key AND w.status = 'running')",
            (user_id, conversation_id, key, confirmed),
        ).fetchone()
        if row is None:
            return None
        card = Card(*row)
        audit.record(conn, "proposal_confirmed" if confirmed else "proposal_cancelled", user_id, key,
                     outcome if isinstance(outcome, str) else outcome(card))
    return card


def record_confirmed(user_id: str, key: str, outcome: str) -> None:
    """For a Confirm whose card a Cancel removed while it was saving. Nothing is added if a Confirm already has its row."""
    with connect(with_vectors=False) as conn:
        audit.lock_user(conn, user_id)
        found = conn.execute(
            "SELECT 1 FROM audit_log WHERE user_id = %s AND action = 'proposal_confirmed' AND thing_id = %s", (user_id, key)
        ).fetchone()
        if found is None:
            audit.record(conn, "proposal_confirmed", user_id, key, outcome)

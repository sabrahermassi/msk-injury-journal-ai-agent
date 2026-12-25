"""The one thing the delete code of every project needs from the agent's waiting cards (app/agent/proposals.py)."""

import psycopg


def forget_card_questions(conn: psycopg.Connection, user_id: str) -> None:
    """A stored question could repeat what is being deleted. Run in the delete's own transaction, so both happen or neither:
    a delete can't be retried once the row is gone. The cards stay."""
    conn.execute("UPDATE proposals SET question = NULL WHERE user_id = %s", (user_id,))

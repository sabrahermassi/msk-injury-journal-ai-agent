"""The audit log: who did what, in the audit_log table. Ids and names only, never text or an email.

A change records its row on its own connection, so both are saved or neither is. A row that can't be written
fails the action: nothing here swallows an error.
"""

import uuid
from contextvars import ContextVar
from typing import Literal

import psycopg
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core import query_log
from app.core.db import connect

Action = Literal[
    "login", "login_failed", "logout", "password_reset", "invite_used", "note_saved", "pdf_saved", "fields_corrected",
    "note_deleted", "pdf_deleted", "fact_deleted", "fact_saved", "proposal_confirmed", "proposal_cancelled",
    "pdf_opened", "account_deleted", "owner_invite", "owner_reset", "owner_end_sessions", "owner_move_data",
]

_request_id: ContextVar[uuid.UUID | None] = ContextVar("audit_request_id", default=None)


class RequestId:
    """One id for each request, so the rows of one request can be found together."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        token = _request_id.set(uuid.uuid4())
        try:
            await self.app(scope, receive, send)
        finally:
            _request_id.reset(token)


def lock_user(conn: psycopg.Connection, user_id: str) -> None:
    """Run before changing a user's saved row. An account delete locks the user first and then the rows, and recording
    locks the user too: in the other order, the two could wait for each other."""
    conn.execute("SELECT 1 FROM users WHERE id = %s FOR KEY SHARE", (user_id,))


def record(conn: psycopg.Connection, action: Action, user_id: str | None, thing_id: object = None, result: str = "ok") -> None:
    """Add one row in the caller's transaction. The request id is the query log's where there is one."""
    trace = query_log.current()
    request_id = trace.request_id if trace else _request_id.get() or uuid.uuid4()
    conn.execute(
        "INSERT INTO audit_log (user_id, action, thing_id, result, request_id) VALUES (%s, %s, %s, %s, %s)",
        (user_id, action, None if thing_id is None else str(thing_id), result, request_id),
    )


def delete_old() -> None:
    """Rows older than 1 year."""
    with connect(with_vectors=False) as conn:
        conn.execute("SELECT delete_old_audit()")

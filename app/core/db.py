import os

import psycopg
from pgvector.psycopg import register_vector

from app.core.env import require_env

# Every connection gives up after this. psycopg waits 130 s by default, and a statement timeout doesn't cover connecting.
CONNECT_TIMEOUT_S = 3

# Short waits for reads on the request path (read_limits=True). A tool call that times out (agent or MCP
# server) leaves its thread running, so a query blocked on a lock must end on its own instead of holding
# a thread and a connection until the lock clears. Same limits as the read-only role (5 s) and the query log.
READ_WAIT_LIMITS = "-c statement_timeout=5000 -c lock_timeout=1000"  # milliseconds

# What the user is told, on every path. Never the database's own text: it can hold connection details.
DATABASE_DOWN = "The journal is unavailable. Is the database running? Try again."
SERVER_STOPPING = ("57P01", "57P02", "57P03")  # shut down by an admin, crashed, still starting


def is_database_down(error: BaseException) -> bool:
    """The database can't be reached: connecting failed, or the connection was lost.

    psycopg.OperationalError alone is too wide: it also covers a slow query (57014) and a lock wait (55P03),
    where the database is up. Those come from Postgres with an error code. A connection that failed or was
    lost has no code, a code of class 08 (connection), or one that says the server is stopping.
    """
    if not isinstance(error, psycopg.OperationalError):
        return False
    code = error.sqlstate
    return code is None or code.startswith("08") or code in SERVER_STOPPING


def connect(with_vectors: bool = True, read_limits: bool = False, admin: bool = False) -> psycopg.Connection:
    """Open a connection to Postgres (DATABASE_URL in .env).

    admin=True is for setup_db and the benchmark only: it uses ADMIN_DATABASE_URL, the user that may change
    the schema and the roles. When ADMIN_DATABASE_URL is not set, DATABASE_URL does both jobs, as before.

    with_vectors=True teaches psycopg the pgvector type, so a vector column comes back as numbers.
    It needs the vector extension to exist, so setup_db connects with with_vectors=False first.
    Connecting always gives up after CONNECT_TIMEOUT_S.
    read_limits=True is for calls that only read: a slow query stops after 5 s, and waiting for a lock stops after 1 s.
    """
    url = (os.environ.get("ADMIN_DATABASE_URL") if admin else None) or require_env("DATABASE_URL")  # noqa: TID251 - optional: only setup_db needs the admin
    if read_limits:
        conn = psycopg.connect(url, connect_timeout=CONNECT_TIMEOUT_S, options=READ_WAIT_LIMITS)  # noqa: TID251 - the one place that connects
    else:
        conn = psycopg.connect(url, connect_timeout=CONNECT_TIMEOUT_S)  # noqa: TID251 - the one place that connects
    if with_vectors:
        register_vector(conn)
    return conn

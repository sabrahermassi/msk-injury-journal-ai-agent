import os
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from app.core.db import connect

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
DOCUMENTS_PATH = Path(__file__).with_name("documents.sql")  # Project 4.2: medical PDFs, and the columns chunks gain
QUERY_LOG_PATH = Path(__file__).parents[1] / "core" / "query_log.sql"  # Project 3: one row per question
WRITE_REQUESTS_PATH = Path(__file__).parents[1] / "agent" / "write_requests.sql"  # Project 4: confirmed writes
MEMORY_FACTS_PATH = Path(__file__).parents[1] / "agent" / "memory_facts.sql"  # Project 4: long-term facts
JOURNAL_VIEW_PATH = Path(__file__).parents[1] / "agent" / "journal_view.sql"  # Project 4: what askDatabase reads


def setup_db() -> None:
    """Create the vector extension, the tables, the indexes, the writer and the read-only user. Safe to run again.

    It connects as ADMIN_DATABASE_URL (or DATABASE_URL when that is not set): the one user that may change the schema.
    """
    with connect(with_vectors=False, admin=True) as conn:
        for path in (SCHEMA_PATH, DOCUMENTS_PATH, QUERY_LOG_PATH, WRITE_REQUESTS_PATH, MEMORY_FACTS_PATH, JOURNAL_VIEW_PATH):
            conn.execute(path.read_text(encoding="utf-8"))  # our own trusted files, never user input
        setup_writer(conn)  # first: it refuses a writer that is also the reader, before the reader is touched
        setup_reader(conn)


# The tables the service reads and writes. A new table is added here, then setup_db is run again.
WRITER_TABLES = ("notes", "chunks", "documents", "query_log", "memory_facts", "write_requests")


def user_of(url_name: str) -> tuple[str, str] | None:
    """The user name and password in an env var that holds a connection URL, or None when it is not set."""
    url = os.environ.get(url_name)  # noqa: TID251 - may be unset
    if not url:
        return None
    info = conninfo_to_dict(url)
    user, password = info.get("user"), info.get("password")
    if not user or not password:
        raise ValueError(f"{url_name} needs a user name and a password")
    return str(user), str(password)


def setup_writer(conn: psycopg.Connection) -> str | None:
    """The user the service reads and writes as, from DATABASE_URL, when ADMIN_DATABASE_URL names the admin.

    It can log in and SELECT, INSERT, UPDATE and DELETE on the tables in WRITER_TABLES, and use their
    sequences. It cannot create, alter or drop anything, and it is no superuser, so a bug or an injection in
    the service can change rows but never the schema or the roles. Returns its name, or None when
    ADMIN_DATABASE_URL is not set (then DATABASE_URL is the admin and nothing is created).
    """
    if not os.environ.get("ADMIN_DATABASE_URL"):  # noqa: TID251 - may be unset
        return None
    writer = user_of("DATABASE_URL")
    assert writer is not None  # connect() would already have failed without DATABASE_URL
    user, password = writer
    current = conn.execute("SELECT current_user, current_database()").fetchone()
    assert current is not None
    if current[0] == user:
        raise ValueError("DATABASE_URL must use its own user, not the one in ADMIN_DATABASE_URL")
    database = conninfo_to_dict(os.environ["DATABASE_URL"]).get("dbname")  # noqa: TID251 - set: user_of read it above
    if database and database != current[1]:
        raise ValueError("DATABASE_URL and ADMIN_DATABASE_URL must name the same database")
    reader = user_of("READER_DATABASE_URL")
    if reader is not None and reader[0] == user:
        raise ValueError("DATABASE_URL and READER_DATABASE_URL must use different users")
    role = conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = %s", (user,)).fetchone()
    if role is not None and role[0]:
        raise ValueError(f"{user} is a superuser: the writer must be a new, plain user")
    name = sql.Identifier(user)
    action = sql.SQL("ALTER" if role else "CREATE")
    conn.execute(sql.SQL("{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}").format(
        action, name, sql.Literal(password)))
    conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(name))
    conn.execute(sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {}").format(name))
    tables = sql.SQL(", ").join(sql.Identifier(table) for table in WRITER_TABLES)
    conn.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO {}").format(tables, name))
    conn.execute(sql.SQL("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {}").format(name))
    check_writer_limited(conn, user)
    return user


def check_writer_limited(conn: psycopg.Connection, user: str) -> None:
    """The GRANTs above only add rights to the writer itself. Rights it gets from a role it belongs to, from
    PUBLIC, or by owning a table would remain: check what it can really do, and refuse to go on.
    A plain writer owns nothing, belongs to no role and can create nothing, anywhere."""
    problems: list[str] = []
    owned = conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_roles r ON r.oid = c.relowner WHERE n.nspname = 'public' AND r.rolname = %s ORDER BY 1",
        (user,),
    ).fetchall()
    if owned:
        problems.append("it owns " + ", ".join(row[0] for row in owned))
    extra = conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
        " AND has_table_privilege(%(user)s, c.oid, 'TRUNCATE, REFERENCES, TRIGGER') ORDER BY 1",
        {"user": user},
    ).fetchall()
    if extra:
        problems.append("it can truncate or add triggers on " + ", ".join(row[0] for row in extra))
    schemas = conn.execute(
        "SELECT nspname FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'"
        " AND has_schema_privilege(%s, oid, 'CREATE') ORDER BY 1",
        (user,),
    ).fetchall()
    if schemas:
        problems.append("it can create objects in schema " + ", ".join(row[0] for row in schemas))
    can_make_schemas = conn.execute("SELECT has_database_privilege(%s, current_database(), 'CREATE')", (user,)).fetchone()
    if can_make_schemas is not None and can_make_schemas[0]:
        problems.append("it can create schemas in this database")
    # Any membership is refused, not only in strong roles: a role it can SET ROLE to (even with INHERIT FALSE)
    # lends it that role's rights, such as owning a table or making roles. MEMBER covers inherit and SET alike.
    member_of = conn.execute(
        "SELECT rolname FROM pg_roles WHERE rolname <> %(user)s AND pg_has_role(%(user)s, oid, 'MEMBER') ORDER BY 1",
        {"user": user},
    ).fetchall()
    if member_of:
        problems.append("it belongs to " + ", ".join(row[0] for row in member_of))
    if problems:
        raise ValueError(
            f"{user} can do more than change rows: {'; '.join(problems)}. Remove those grants and memberships "
            "(and any grant to PUBLIC), then run setup_db again."
        )


def setup_reader(conn: psycopg.Connection) -> str | None:
    """The read-only user askDatabase runs as, from READER_DATABASE_URL in .env.

    It can log in and read the journal view. Nothing else: no table, no write, and every transaction
    is read-only with a time limit. Returns its name, or None when READER_DATABASE_URL is not set.
    """
    url = os.environ.get("READER_DATABASE_URL")  # noqa: TID251 - may be unset
    if not url:
        return None
    info = conninfo_to_dict(url)
    user, password = info.get("user"), info.get("password")
    if not user or not password:
        raise ValueError("READER_DATABASE_URL needs a user name and a password")
    current = conn.execute("SELECT current_user").fetchone()
    if current is not None and current[0] == user:
        raise ValueError("READER_DATABASE_URL must use its own user, not the one in DATABASE_URL")
    role = conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = %s", (str(user),)).fetchone()
    if role is not None and role[0]:
        raise ValueError(f"{user} is a superuser: the read-only user must be a new, plain user")
    name = sql.Identifier(str(user))
    action = sql.SQL("ALTER" if role else "CREATE")
    conn.execute(sql.SQL("{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}").format(
        action, name, sql.Literal(str(password))))
    conn.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(name))
    conn.execute(sql.SQL("ALTER ROLE {} SET statement_timeout = '5s'").format(name))
    conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(name))
    conn.execute(sql.SQL("GRANT SELECT ON journal TO {}").format(name))
    check_reader_isolated(conn, str(user))
    return str(user)


def check_reader_isolated(conn: psycopg.Connection, user: str) -> None:
    """The REVOKE above only removes grants made to the reader itself. Access it gets from a role it
    belongs to, or from PUBLIC, would remain: check what it can really reach, and refuse to go on."""
    reachable = conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'm', 'p', 'f')"
        " AND (has_table_privilege(%(user)s, c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')"
        "      OR (c.relname <> 'journal' AND has_table_privilege(%(user)s, c.oid, 'SELECT')))"
        " ORDER BY 1",
        {"user": user},
    ).fetchall()
    if reachable:
        names = ", ".join(row[0] for row in reachable)
        raise ValueError(
            f"{user} can still reach {names}. It must only read the journal view: remove its other grants, "
            "its role memberships and any grant to PUBLIC, then run setup_db again."
        )


def main() -> None:
    setup_db()
    print("Database ready: tables notes, documents, chunks, query_log, write_requests and memory_facts, view journal.")
    if not os.environ.get("ADMIN_DATABASE_URL"):  # noqa: TID251 - may be unset
        print("ADMIN_DATABASE_URL is not set: no writer user, so the service still runs as DATABASE_URL's user, "
              "which can also change the schema. Set it to the admin user and DATABASE_URL to a new writer user.")
    if not os.environ.get("READER_DATABASE_URL"):  # noqa: TID251 - may be unset
        print("READER_DATABASE_URL is not set: no read-only user, so askDatabase can't run (step 9).")


if __name__ == "__main__":
    main()

"""Accounts, sessions and one-time links (docs/redesign/system-design.md, "Who is logged in").

Only SHA-256 hashes of session ids and link codes are stored. No password, code or session id is ever logged.

The owner's commands:
    uv run --env-file .env python -m app.core.accounts invite
    uv run --env-file .env python -m app.core.accounts reset <email>
    uv run --env-file .env python -m app.core.accounts end-sessions <email>
    uv run --env-file .env python -m app.core.accounts move-data <old user> <email>   (back up first, and stop the app)
"""

import argparse
import hashlib
import secrets
import threading
import uuid
from dataclasses import dataclass

import psycopg
from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from psycopg import sql

from app.core import audit
from app.core.allowed_callers import DEFAULT_ORIGINS, from_setting
from app.core.db import DATABASE_DOWN, connect, is_database_down

MIN_PASSWORD = 12
MAX_PASSWORD = 1024
MAX_EMAIL = 254
INVITE_DAYS = 7
RESET_HOURS = 1
IDLE_DAYS = 7
MAX_DAYS = 30

# RFC 9106's second recommended setting: 3 passes over 64 MiB, 4 lanes. So only 2 checks at a time.
MEMORY_KIB = 64 * 1024
PASSWORD_CHECKS = threading.BoundedSemaphore(2)


class BadLink(Exception):
    """The link is unknown, used or ended. One error for all three, so none can be told apart."""


class EmailInUse(Exception):
    pass


class WeakPassword(Exception):
    pass


class NotMoved(Exception):
    """The rows could not be moved. Nothing changed. The text names a table, never a row."""


@dataclass(frozen=True)
class User:
    id: str
    email: str | None


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8", "surrogatepass")).hexdigest()


def clean_email(email: str) -> str | None:
    """The email as it is stored, or None when it can't be one."""
    email = email.strip().lower()
    name, _, domain = email.partition("@")
    if not name or not domain or "@" in domain or " " in email or len(email) > MAX_EMAIL or not email.isprintable():
        return None
    return email


def hash_password(password: str) -> str:
    with PASSWORD_CHECKS:
        kdf = Argon2id(salt=secrets.token_bytes(16), length=32, iterations=3, lanes=4, memory_cost=MEMORY_KIB)
        return kdf.derive_phc_encoded(password.encode("utf-8", "surrogatepass"))


def password_matches(password: str, stored: str) -> bool:
    with PASSWORD_CHECKS:
        try:
            Argon2id.verify_phc_encoded(password.encode("utf-8", "surrogatepass"), stored)
        except InvalidKey:
            return False
        return True


# Checked when there is no account, so an unknown email takes as long as a wrong password.
NO_ACCOUNT_HASH = hash_password(secrets.token_urlsafe(32))


def check_new_password(password: str) -> None:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise WeakPassword


def start_session(conn: psycopg.Connection, user_id: str) -> str:
    """A new session id, never one the caller brought. Returns it; only its hash is kept."""
    session_id = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO sessions (id_hash, user_id, expires_at) VALUES (%s, %s, now() + make_interval(days => %s))",
        (digest(session_id), user_id, MAX_DAYS),
    )
    return session_id


def log_in(email: str, password: str) -> str | None:
    """A new session id, or None for a wrong password and an unknown email alike."""
    cleaned = clean_email(email)
    with connect(with_vectors=False) as conn:
        row = conn.execute("SELECT id, password_hash FROM users WHERE email = %s", (cleaned,)).fetchone()
    stored = row[1] if row and row[1] else NO_ACCOUNT_HASH
    right = password_matches(password, stored)  # checked for an unknown email too, so both take as long
    with connect(with_vectors=False) as conn:
        # Locked, so a password reset in between can't leave behind a session made with the old password.
        now = conn.execute("SELECT password_hash FROM users WHERE id = %s FOR UPDATE", (row[0],)).fetchone() if row else None
        if row is None or now is None or not right or now[0] != stored:
            # Never the email: an unknown one, or an account deleted in between, is recorded with no user.
            audit.record(conn, "login_failed", str(row[0]) if row and now else None, result="refused")
            return None
        audit.record(conn, "login", str(row[0]))
        return start_session(conn, row[0])


def signed_in(session_id: str) -> User | None:
    """Whose session this is, or None when it is unknown or ended. Counts as a use of it."""
    with connect(with_vectors=False) as conn:
        row = conn.execute(
            "UPDATE sessions s SET last_used_at = now() FROM users u"
            " WHERE u.id = s.user_id AND s.id_hash = %s AND s.expires_at > now()"
            " AND s.last_used_at > now() - make_interval(days => %s) RETURNING u.id, u.email",
            (digest(session_id), IDLE_DAYS),
        ).fetchone()
    return User(row[0], row[1]) if row else None


def log_out(session_id: str) -> None:
    with connect(with_vectors=False) as conn:
        found = conn.execute("SELECT user_id FROM sessions WHERE id_hash = %s", (digest(session_id),)).fetchone()
        if found is None:
            return
        audit.lock_user(conn, str(found[0]))
        row = conn.execute("DELETE FROM sessions WHERE id_hash = %s RETURNING user_id", (digest(session_id),)).fetchone()
        if row is not None:
            audit.record(conn, "logout", str(row[0]))


def end_sessions(user_id: str, action: audit.Action = "logout") -> None:
    with connect(with_vectors=False) as conn:
        # Waits for a log in that is under way, so its new session is ended too.
        conn.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (user_id,))
        conn.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
        audit.record(conn, action, user_id, result="all")


def make_link(kind: str, user_id: str | None, hours: int) -> str:
    """A new one-time code for an invite (no user) or a reset (that user)."""
    code = secrets.token_urlsafe(32)
    with connect(with_vectors=False) as conn:
        conn.execute(
            "INSERT INTO login_links (code_hash, kind, user_id, expires_at)"
            " VALUES (%s, %s, %s, now() + make_interval(hours => %s))",
            (digest(code), kind, user_id, hours),
        )
        audit.record(conn, "owner_invite" if kind == "invite" else "owner_reset", user_id)
    return code


def make_invite() -> str:
    return make_link("invite", None, INVITE_DAYS * 24)


def make_reset(user_id: str) -> str:
    return make_link("reset", user_id, RESET_HOURS)


def use_link(conn: psycopg.Connection, code: str, kind: str) -> str | None:
    """Mark the link used, in the caller's transaction: if that fails, the link stays unused. Returns its user."""
    row = conn.execute(
        "UPDATE login_links SET used_at = now() WHERE code_hash = %s AND kind = %s AND used_at IS NULL"
        " AND expires_at > now() RETURNING user_id",
        (digest(code), kind),
    ).fetchone()
    if row is None:
        raise BadLink
    return None if row[0] is None else str(row[0])


def accept_invite(code: str, email: str, password: str) -> str:
    """Make the account and log it in. The email is already cleaned. Returns the new session id."""
    check_new_password(password)
    password_hash = hash_password(password)
    user_id = str(uuid.uuid4())
    with connect(with_vectors=False) as conn:
        use_link(conn, code, "invite")
        try:
            conn.execute("INSERT INTO users (id, email, password_hash) VALUES (%s, %s, %s)", (user_id, email, password_hash))
        except psycopg.errors.UniqueViolation as error:
            raise EmailInUse from error
        audit.record(conn, "invite_used", user_id)
        return start_session(conn, user_id)


def reset_password(code: str, password: str) -> None:
    """Set the new password, and end every session and every other reset link of that user."""
    check_new_password(password)
    password_hash = hash_password(password)
    with connect(with_vectors=False) as conn:
        # The user first, so two links of one user used at the same moment take turns and only one works.
        conn.execute(
            "SELECT 1 FROM users WHERE id = (SELECT user_id FROM login_links WHERE code_hash = %s) FOR UPDATE", (digest(code),)
        )
        user_id = use_link(conn, code, "reset")
        conn.execute("UPDATE login_links SET used_at = now() WHERE user_id = %s AND used_at IS NULL", (user_id,))
        conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (password_hash, user_id))
        conn.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
        audit.record(conn, "password_reset", user_id)


def user_id_of(email: str) -> str | None:
    with connect(with_vectors=False) as conn:
        row = conn.execute("SELECT id FROM users WHERE email = %s", (clean_email(email),)).fetchone()
    return str(row[0]) if row else None


def terminal_user(email: str | None, setting: str) -> str:
    """Whose journal a terminal program opens. It stops when the setting is missing or names no account."""
    if not email or not email.strip():
        raise SystemExit(f"Whose journal? Set {setting} to the email of your account.")
    try:
        user_id = user_id_of(email)
    except psycopg.OperationalError as error:
        if is_database_down(error):  # never the driver's own text: it can hold connection details
            raise SystemExit(DATABASE_DOWN) from None
        raise
    if user_id is None:
        raise SystemExit(f"No account has the email in {setting}. Check the spelling.")
    return user_id


# How someone logs in, not what they saved: moving a session would log the old user's browser in as the new one.
LOGIN_TABLES = ("sessions", "login_links")
AUDIT_TABLE = "audit_log"  # append-only: no delete or move touches its rows, but delete_audit_of()


def tables_with_a_user(conn: psycopg.Connection) -> list[str]:
    """Every table with a user_id, read from the database, so a new table can't be forgotten."""
    rows = conn.execute(
        "SELECT c.relname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE a.attname = 'user_id' AND NOT a.attisdropped AND c.relkind IN ('r', 'p') AND n.nspname = 'public' ORDER BY 1"
    ).fetchall()
    return [str(row[0]) for row in rows]


def move_data(old_user: str, new_user: str) -> dict[str, int]:
    """Give every row of one user to another, all or nothing. Returns how many rows moved in each table."""
    moved: dict[str, int] = {}
    with connect(with_vectors=False) as conn:
        for table in tables_with_a_user(conn):
            if table in (*LOGIN_TABLES, AUDIT_TABLE):
                continue
            query = sql.SQL("UPDATE {} SET user_id = %s WHERE user_id = %s").format(sql.Identifier(table))
            try:
                moved[table] = conn.execute(query, (new_user, old_user)).rowcount
            except psycopg.errors.UniqueViolation:
                raise NotMoved(f"Nothing was moved: both users have the same row in {table}.") from None  # its text holds the row
        audit.record(conn, "owner_move_data", new_user)
    return moved


def web_address() -> str:
    """Where the pages are: the first allowed Origin. The code goes after #, which a browser never sends."""
    return from_setting("ALLOWED_ORIGINS", DEFAULT_ORIGINS)[0].rstrip("/")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Accounts: invite links, reset links, ending sessions.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("invite", help=f"print a link to make one account (works once, {INVITE_DAYS} days)")
    for name, text in (("reset", f"print a link to choose a new password (works once, {RESET_HOURS} hour)"),
                       ("end-sessions", "log one user out everywhere")):
        commands.add_parser(name, help=text).add_argument("email")
    move = commands.add_parser("move-data", help="give every note, PDF, fact and log row of one user to an account")
    move.add_argument("old_user", help="the user id the rows have now, for example demo")
    move.add_argument("email", help="the account that gets them")
    args = parser.parse_args(argv)

    if args.command == "invite":
        print(f"{web_address()}/invite#{make_invite()}")
        return
    user_id = user_id_of(args.email)
    if user_id is None:
        raise SystemExit("No account has this email. Check the spelling, or make an invite.")
    if args.command == "reset":
        print(f"{web_address()}/reset#{make_reset(user_id)}")
    elif args.command == "move-data":
        try:
            moved = move_data(args.old_user, user_id)
        except NotMoved as error:
            raise SystemExit(str(error)) from None
        print("Rows moved:", *(f"  {table}: {count}" for table, count in moved.items()), sep="\n")
    else:
        end_sessions(user_id, "owner_end_sessions")
        print("Every session of this account has ended.")


if __name__ == "__main__":
    main()

"""Delete an account and everything it saved. Here and not in app/core, because the PDF files are Ask Notes'."""

import logging
import secrets
from pathlib import Path

from psycopg import sql

from app.ask_notes.ingest_document import FileNotDeleted, final_path, lock_file
from app.core import accounts
from app.core.db import connect

logger = logging.getLogger(__name__)


class WrongPassword(Exception):
    pass


def delete_account(user_id: str, password: str) -> None:
    """Every row of this user in every table with a user_id, then the account, in one transaction.

    A PDF file goes too, unless another user saved the same one. A transaction can't bring a removed file back, so each
    file is only renamed until the commit: if anything fails, the rows and the files both stay."""
    with connect(with_vectors=False) as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = %s", (user_id,)).fetchone()
    stored = str(row[0]) if row and row[0] else accounts.NO_ACCOUNT_HASH
    if not accounts.password_matches(password, stored) or row is None:
        raise WrongPassword
    moved: list[tuple[Path, Path]] = []  # (the file's name, its name until the commit)
    try:
        with connect(with_vectors=False) as conn:
            # Locked, so a log in or a password reset under way waits, and finds no account.
            now = conn.execute("SELECT password_hash FROM users WHERE id = %s FOR UPDATE", (user_id,)).fetchone()
            if now is None or now[0] != stored:
                raise WrongPassword
            rows = conn.execute("DELETE FROM documents WHERE user_id = %s RETURNING file_hash", (user_id,)).fetchall()
            for table in accounts.tables_with_a_user(conn):
                conn.execute(sql.SQL("DELETE FROM {} WHERE user_id = %s").format(sql.Identifier(table)), (user_id,))
            conn.execute("DELETE FROM users WHERE id = %s", (user_id,))
            conn.execute("INSERT INTO deleted_users (id) VALUES (%s)", (user_id,))  # refuses a save still running
            for sha in sorted({str(found[0]) for found in rows}):  # one order, so two deletes can't wait for each other
                lock_file(conn, sha)
                # Every user on purpose: the file is shared by all documents with this hash. Only whether one exists is read.
                if conn.execute("SELECT 1 FROM documents WHERE file_hash = %s LIMIT 1", (sha,)).fetchone() is None:
                    move_aside(final_path(sha), moved)
    except BaseException:
        for path, aside in moved:
            aside.replace(path)
        raise
    for _, aside in moved:
        try:
            aside.unlink(missing_ok=True)
        except OSError as error:  # the account is gone already, so this can only be logged
            logger.error("a deleted account's file %s stays on disk: %s", aside.name, type(error).__name__)
    logger.info("an account was deleted")


def move_aside(path: Path, moved: list[tuple[Path, Path]]) -> None:
    # Not ".tmp": startup removes old .tmp files, and this one is still a saved document's until the commit.
    aside = path.with_name(f"{path.name}.{secrets.token_hex(8)}.deleting")
    try:
        path.rename(aside)
    except FileNotFoundError:
        return
    except OSError as error:
        logger.error("account not deleted, a file could not be removed: %s", type(error).__name__)
        raise FileNotDeleted from error
    moved.append((path, aside))
